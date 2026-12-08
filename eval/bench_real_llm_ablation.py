"""Real Open-Source LLM (Qwen3-8B) 3-Arm Multi-Table Text2SQL Ablation Benchmark.

Evaluates 32 multi-table analytical queries (2-5 table JOINs, GROUP BY/HAVING,
LEFT JOIN, window functions, subqueries) across a 28-table schema
(12-table Enterprise BI + 16-table official Spider `sakila_1` distractor/domain tables):

  Arm A (Baseline)      : Full 28-table DDL in prompt, single-shot SQL generation
  Arm B (+ Schema Link) : Dynamic Schema Linking (Top-K DDL + Enum Grounding + Golden SQL + FK Bridge)
  Arm C (Full System)   : Arm B + SQLGlot AST Guard + Execute -> Error Parse -> Repair
                          (Max_Retries=3 + duplicate-error SHA-256 hash circuit breaker)

Run on remote GPU server (wp) using existing cached Qwen/Qwen3-8B weights:
  HF_HOME=/home/teamwork/zhangman/.cache/hf CUDA_VISIBLE_DEVICES=1 \
  /opt/miniconda3/envs/yueyin/bin/python eval/bench_real_llm_ablation.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from app.agents.text2sql_graph import Text2SQLSelfHealingAgent
from app.core.config import Settings
from app.db.session import DatabaseManager
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker
from app.services.sql_guard import SQLAstGuard, strip_sql_fences

ROOT = Path(__file__).resolve().parent.parent

# ============================================================================
# 16-table Spider `sakila_1` SQLite DDL + realistic seed rows (added alongside
# the 12-table Enterprise BI DB to form a real 28-table multi-domain database)
# ============================================================================
SAKILA_16_SQLITE_SQL = """
CREATE TABLE IF NOT EXISTS language (
    language_id INTEGER PRIMARY KEY,
    name VARCHAR(20) NOT NULL
);
CREATE TABLE IF NOT EXISTS country (
    country_id INTEGER PRIMARY KEY,
    country VARCHAR(50) NOT NULL
);
CREATE TABLE IF NOT EXISTS city (
    city_id INTEGER PRIMARY KEY,
    city VARCHAR(50) NOT NULL,
    country_id INTEGER NOT NULL REFERENCES country(country_id)
);
CREATE TABLE IF NOT EXISTS address (
    address_id INTEGER PRIMARY KEY,
    address VARCHAR(80) NOT NULL,
    district VARCHAR(40) NOT NULL,
    city_id INTEGER NOT NULL REFERENCES city(city_id)
);
CREATE TABLE IF NOT EXISTS store (
    store_id INTEGER PRIMARY KEY,
    manager_staff_id INTEGER NOT NULL,
    address_id INTEGER NOT NULL REFERENCES address(address_id)
);
CREATE TABLE IF NOT EXISTS staff (
    staff_id INTEGER PRIMARY KEY,
    first_name VARCHAR(45) NOT NULL,
    last_name VARCHAR(45) NOT NULL,
    address_id INTEGER NOT NULL REFERENCES address(address_id),
    store_id INTEGER NOT NULL REFERENCES store(store_id),
    active INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS customer (
    customer_id INTEGER PRIMARY KEY,
    store_id INTEGER NOT NULL REFERENCES store(store_id),
    first_name VARCHAR(45) NOT NULL,
    last_name VARCHAR(45) NOT NULL,
    address_id INTEGER NOT NULL REFERENCES address(address_id),
    active INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS actor (
    actor_id INTEGER PRIMARY KEY,
    first_name VARCHAR(45) NOT NULL,
    last_name VARCHAR(45) NOT NULL
);
CREATE TABLE IF NOT EXISTS category (
    category_id INTEGER PRIMARY KEY,
    name VARCHAR(25) NOT NULL
);
CREATE TABLE IF NOT EXISTS film (
    film_id INTEGER PRIMARY KEY,
    title VARCHAR(128) NOT NULL,
    release_year INTEGER NOT NULL,
    language_id INTEGER NOT NULL REFERENCES language(language_id),
    rental_rate DECIMAL(4,2) NOT NULL,
    replacement_cost DECIMAL(5,2) NOT NULL,
    rating VARCHAR(10) NOT NULL
);
CREATE TABLE IF NOT EXISTS film_text (
    film_id INTEGER PRIMARY KEY REFERENCES film(film_id),
    title VARCHAR(128) NOT NULL,
    description TEXT
);
CREATE TABLE IF NOT EXISTS film_actor (
    actor_id INTEGER NOT NULL REFERENCES actor(actor_id),
    film_id INTEGER NOT NULL REFERENCES film(film_id),
    PRIMARY KEY (actor_id, film_id)
);
CREATE TABLE IF NOT EXISTS film_category (
    film_id INTEGER NOT NULL REFERENCES film(film_id),
    category_id INTEGER NOT NULL REFERENCES category(category_id),
    PRIMARY KEY (film_id, category_id)
);
CREATE TABLE IF NOT EXISTS inventory (
    inventory_id INTEGER PRIMARY KEY,
    film_id INTEGER NOT NULL REFERENCES film(film_id),
    store_id INTEGER NOT NULL REFERENCES store(store_id)
);
CREATE TABLE IF NOT EXISTS rental (
    rental_id INTEGER PRIMARY KEY,
    rental_date VARCHAR(32) NOT NULL,
    inventory_id INTEGER NOT NULL REFERENCES inventory(inventory_id),
    customer_id INTEGER NOT NULL REFERENCES customer(customer_id),
    return_date VARCHAR(32),
    staff_id INTEGER NOT NULL REFERENCES staff(staff_id)
);
CREATE TABLE IF NOT EXISTS payment (
    payment_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customer(customer_id),
    staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    rental_id INTEGER NOT NULL REFERENCES rental(rental_id),
    amount DECIMAL(5,2) NOT NULL,
    payment_date VARCHAR(32) NOT NULL
);

INSERT INTO language VALUES (1, 'English'), (2, 'Japanese'), (3, 'French');
INSERT INTO country VALUES (1, 'United States'), (2, 'Japan'), (3, 'France');
INSERT INTO city VALUES (1, 'New York', 1), (2, 'Tokyo', 2), (3, 'Paris', 3);
INSERT INTO address VALUES
  (1, '100 Main St', 'NY', 1), (2, '200 Shibuya', 'Tokyo', 2), (3, '300 Rue Rivoli', 'IDF', 3),
  (4, '400 Broadway', 'NY', 1), (5, '500 Ginza', 'Tokyo', 2);
INSERT INTO store VALUES (1, 1, 1), (2, 2, 2);
INSERT INTO staff VALUES (1, 'Mike', 'Hillyer', 1, 1, 1), (2, 'Jon', 'Stephens', 2, 2, 1);
INSERT INTO customer VALUES
  (1, 1, 'Mary', 'Smith', 4, 1), (2, 1, 'Patricia', 'Johnson', 1, 1),
  (3, 2, 'Kenji', 'Sato', 5, 1), (4, 2, 'Claire', 'Dubois', 3, 0);
INSERT INTO actor VALUES (1, 'Penelope', 'Guiness'), (2, 'Nick', 'Wahlberg'), (3, 'Ed', 'Chase');
INSERT INTO category VALUES (1, 'Action'), (2, 'Sci-Fi'), (3, 'Drama');
INSERT INTO film VALUES
  (1, 'Academy Dinosaur', 2020, 1, 4.99, 20.99, 'PG'),
  (2, 'Tokyo Drift Neo', 2021, 2, 2.99, 15.99, 'PG-13'),
  (3, 'Paris Midnight', 2022, 3, 3.99, 18.99, 'R'),
  (4, 'Quantum Edge', 2023, 1, 4.99, 24.99, 'PG-13');
INSERT INTO film_text VALUES
  (1, 'Academy Dinosaur', 'Action adventure'), (2, 'Tokyo Drift Neo', 'Racing sci-fi'),
  (3, 'Paris Midnight', 'French drama'), (4, 'Quantum Edge', 'Sci-fi thriller');
INSERT INTO film_actor VALUES (1, 1), (1, 4), (2, 1), (2, 2), (3, 3);
INSERT INTO film_category VALUES (1, 1), (2, 2), (3, 3), (4, 2);
INSERT INTO inventory VALUES (1, 1, 1), (2, 2, 2), (3, 3, 2), (4, 4, 1);
INSERT INTO rental VALUES
  (1, '2026-01-10', 1, 1, '2026-01-14', 1),
  (2, '2026-01-15', 4, 1, '2026-01-18', 1),
  (3, '2026-02-01', 2, 3, '2026-02-05', 2),
  (4, '2026-02-10', 3, 4, '2026-02-15', 2),
  (5, '2026-03-01', 1, 2, '2026-03-04', 1);
INSERT INTO payment VALUES
  (1, 1, 1, 1, 4.99, '2026-01-10'),
  (2, 1, 1, 2, 4.99, '2026-01-15'),
  (3, 3, 2, 3, 2.99, '2026-02-01'),
  (4, 4, 2, 4, 3.99, '2026-02-10'),
  (5, 2, 1, 5, 4.99, '2026-03-01');
"""

# ============================================================================
# 32 Real Multi-Table Analytical Queries (BI 12 tables + Spider sakila_1 16 tables)
# Covering: 2-5 table JOINs, GROUP BY + HAVING, LEFT JOIN, Window Functions, Subqueries
# ============================================================================
BENCHMARK_32_QUERIES: list[dict[str, Any]] = [
    # --- Enterprise BI Domain (20 multi-table queries) ---
    {
        "id": "bi01",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计各大区已完成订单的总净销售额和订单数，按净销售额降序排列",
        "gold_sql": "SELECT r.region_name, COUNT(DISTINCT o.order_id) AS completed_orders, ROUND(SUM(o.net_amount), 2) AS total_net_revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id WHERE o.order_status = 'Completed' GROUP BY r.region_name ORDER BY total_net_revenue DESC",
    },
    {
        "id": "bi02",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "查询华东区所有已完成订单的订单号、客户姓名和净销售额，按净销售额降序排列",
        "gold_sql": "SELECT o.order_no, c.customer_name, o.net_amount FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id WHERE r.region_name = 'East China' AND o.order_status = 'Completed' ORDER BY o.net_amount DESC",
    },
    {
        "id": "bi03",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "查询每个商品品类的总销量和销售总额，按销售总额降序排列",
        "gold_sql": "SELECT cat.category_name, SUM(oi.quantity) AS total_qty, ROUND(SUM(oi.subtotal), 2) AS gross_sales FROM order_items oi JOIN products p ON oi.product_id = p.product_id JOIN categories cat ON p.category_id = cat.category_id GROUP BY cat.category_name ORDER BY gross_sales DESC",
    },
    {
        "id": "bi04",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "统计各商家在已完成订单中的销售额和毛利润（毛利润=小计减去数量乘以成本价），按毛利润降序排列",
        "gold_sql": "SELECT m.merchant_name, ROUND(SUM(oi.subtotal), 2) AS sales_amount, ROUND(SUM(oi.subtotal - oi.quantity * p.cost_price), 2) AS gross_profit FROM merchants m JOIN products p ON m.merchant_id = p.merchant_id JOIN order_items oi ON p.product_id = oi.product_id JOIN orders o ON oi.order_id = o.order_id WHERE o.order_status = 'Completed' GROUP BY m.merchant_name ORDER BY gross_profit DESC",
    },
    {
        "id": "bi05",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "按支付方式统计成功支付的订单笔数和实付总金额，按实付总金额降序",
        "gold_sql": "SELECT payment_method, COUNT(*) AS payment_count, ROUND(SUM(paid_amount), 2) AS total_paid FROM payments WHERE payment_status = 'Succeeded' GROUP BY payment_method ORDER BY total_paid DESC",
    },
    {
        "id": "bi06",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计各营销活动的预算、归因总收入和投入产出比ROI（归因总收入除以预算），按归因总收入降序",
        "gold_sql": "SELECT mc.campaign_name, mc.budget, ROUND(COALESCE(SUM(ca.attributed_revenue), 0), 2) AS attributed_revenue, ROUND(COALESCE(SUM(ca.attributed_revenue), 0) / mc.budget, 4) AS roi FROM marketing_campaigns mc LEFT JOIN campaign_attributions ca ON mc.campaign_id = ca.campaign_id GROUP BY mc.campaign_id, mc.campaign_name, mc.budget ORDER BY attributed_revenue DESC",
    },
    {
        "id": "bi07",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计不同会员等级客户在已完成订单中的订单数、平均客单价和总消费额，按总消费额降序",
        "gold_sql": "SELECT c.membership_tier, COUNT(o.order_id) AS order_cnt, ROUND(AVG(o.net_amount), 2) AS avg_order_value, ROUND(SUM(o.net_amount), 2) AS total_spend FROM customers c JOIN orders o ON c.customer_id = o.customer_id WHERE o.order_status = 'Completed' GROUP BY c.membership_tier ORDER BY total_spend DESC",
    },
    {
        "id": "bi08",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计各物流承运商的发货单数、总运费和已签收单数，按发货单数降序",
        "gold_sql": "SELECT carrier, COUNT(*) AS total_shipments, ROUND(SUM(shipping_fee), 2) AS total_fee, SUM(CASE WHEN ship_status = 'Delivered' THEN 1 ELSE 0 END) AS delivered_cnt FROM shipments GROUP BY carrier ORDER BY total_shipments DESC",
    },
    {
        "id": "bi09",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "查询退款订单对应的订单号、客户城市、商品品类名称、退款原因和退款金额，按退款金额降序",
        "gold_sql": "SELECT o.order_no, c.city, cat.category_name, r.refund_reason, r.refund_amount FROM refunds r JOIN orders o ON r.order_id = o.order_id JOIN customers c ON o.customer_id = c.customer_id JOIN order_items oi ON o.order_id = oi.order_id JOIN products p ON oi.product_id = p.product_id JOIN categories cat ON p.category_id = cat.category_id ORDER BY r.refund_amount DESC",
    },
    {
        "id": "bi10",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计各销售渠道非取消订单的月度（YYYY-MM）订单数和净销售额，按月份升序、净销售额降序",
        "gold_sql": "SELECT SUBSTR(order_date, 1, 7) AS order_month, sales_channel, COUNT(*) AS order_cnt, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders WHERE order_status != 'Cancelled' GROUP BY SUBSTR(order_date, 1, 7), sales_channel ORDER BY order_month ASC, net_revenue DESC",
    },
    {
        "id": "bi11",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "查询已完成订单总消费金额超过5000元的客户姓名、城市和总消费金额，按总消费金额降序",
        "gold_sql": "SELECT c.customer_name, c.city, ROUND(SUM(o.net_amount), 2) AS total_spend FROM customers c JOIN orders o ON c.customer_id = o.customer_id WHERE o.order_status = 'Completed' GROUP BY c.customer_id, c.customer_name, c.city HAVING SUM(o.net_amount) > 5000 ORDER BY total_spend DESC",
    },
    {
        "id": "bi12",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "查询使用支付宝支付成功的所有订单号、客户姓名和实付金额，按实付金额降序",
        "gold_sql": "SELECT o.order_no, c.customer_name, p.paid_amount FROM payments p JOIN orders o ON p.order_id = o.order_id JOIN customers c ON o.customer_id = c.customer_id WHERE p.payment_method = 'Alipay' AND p.payment_status = 'Succeeded' ORDER BY p.paid_amount DESC",
    },
    {
        "id": "bi13",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计抖音和小红书两个渠道的营销活动总预算和归因总收入",
        "gold_sql": "SELECT mc.channel, ROUND(SUM(DISTINCT mc.budget), 2) AS total_budget, ROUND(COALESCE(SUM(ca.attributed_revenue), 0), 2) AS total_attr_rev FROM marketing_campaigns mc LEFT JOIN campaign_attributions ca ON mc.campaign_id = ca.campaign_id WHERE mc.channel IN ('Douyin', 'Xiaohongshu') GROUP BY mc.channel ORDER BY total_attr_rev DESC",
    },
    {
        "id": "bi14",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "统计各一级类目（parent_category）下的在售商品数量（Active）和平均售价，按平均售价降序",
        "gold_sql": "SELECT cat.parent_category, COUNT(p.product_id) AS active_products, ROUND(AVG(p.unit_price), 2) AS avg_price FROM categories cat JOIN products p ON cat.category_id = p.category_id WHERE p.product_status = 'Active' GROUP BY cat.parent_category ORDER BY avg_price DESC",
    },
    {
        "id": "bi15",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "查询每个大区内已完成订单净销售额排名第1的客户姓名、大区名和总净销售额",
        "gold_sql": "WITH ranked AS (SELECT r.region_name, c.customer_name, ROUND(SUM(o.net_amount), 2) AS total_rev, ROW_NUMBER() OVER (PARTITION BY r.region_name ORDER BY SUM(o.net_amount) DESC) AS rn FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id WHERE o.order_status = 'Completed' GROUP BY r.region_name, c.customer_id, c.customer_name) SELECT region_name, customer_name, total_rev FROM ranked WHERE rn = 1 ORDER BY total_rev DESC",
    },
    {
        "id": "bi16",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "查询上海仓库通过顺丰发货的订单号、物流状态和发货时间",
        "gold_sql": "SELECT o.order_no, s.ship_status, s.shipped_at FROM shipments s JOIN orders o ON s.order_id = o.order_id WHERE s.warehouse_city = 'Shanghai' AND s.carrier = 'SFExpress' ORDER BY s.shipped_at ASC",
    },
    {
        "id": "bi17",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "统计各获客渠道（acquisition_channel）的客户数量及他们在已完成订单中的总净销售额",
        "gold_sql": "SELECT c.acquisition_channel, COUNT(DISTINCT c.customer_id) AS customer_cnt, ROUND(COALESCE(SUM(o.net_amount), 0), 2) AS total_net_rev FROM customers c LEFT JOIN orders o ON c.customer_id = o.customer_id AND o.order_status = 'Completed' GROUP BY c.acquisition_channel ORDER BY total_net_rev DESC",
    },
    {
        "id": "bi18",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "查询所有发生过支付失败的订单号、订单状态、客户姓名和支付方式",
        "gold_sql": "SELECT o.order_no, o.order_status, c.customer_name, p.payment_method FROM payments p JOIN orders o ON p.order_id = o.order_id JOIN customers c ON o.customer_id = c.customer_id WHERE p.payment_status = 'Failed'",
    },
    {
        "id": "bi19",
        "domain": "bi_12",
        "difficulty": "medium",
        "question": "查询各触点类型（touchpoint_type）的归因订单数和归因总收入，按归因总收入降序",
        "gold_sql": "SELECT touchpoint_type, COUNT(DISTINCT order_id) AS order_cnt, ROUND(SUM(attributed_revenue), 2) AS total_attributed_revenue FROM campaign_attributions GROUP BY touchpoint_type ORDER BY total_attributed_revenue DESC",
    },
    {
        "id": "bi20",
        "domain": "bi_12",
        "difficulty": "hard",
        "question": "查询销量最高的前3个商品名称、所属商家名称和总销量",
        "gold_sql": "SELECT p.product_name, m.merchant_name, SUM(oi.quantity) AS total_qty FROM order_items oi JOIN products p ON oi.product_id = p.product_id JOIN merchants m ON p.merchant_id = m.merchant_id GROUP BY p.product_id, p.product_name, m.merchant_name ORDER BY total_qty DESC LIMIT 3",
    },
    # --- Spider `sakila_1` 16-table Domain (12 multi-table queries) ---
    {
        "id": "sk01",
        "domain": "spider_sakila_16",
        "difficulty": "hard",
        "question": "List total payment amount by customer country, ordered by total amount descending",
        "gold_sql": "SELECT co.country, ROUND(SUM(p.amount), 2) AS total_amount FROM payment p JOIN customer c ON p.customer_id = c.customer_id JOIN address a ON c.address_id = a.address_id JOIN city ci ON a.city_id = ci.city_id JOIN country co ON ci.country_id = co.country_id GROUP BY co.country ORDER BY total_amount DESC",
    },
    {
        "id": "sk02",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "Count the number of rentals per film title, ordered by rental count descending",
        "gold_sql": "SELECT f.title, COUNT(r.rental_id) AS rental_cnt FROM film f JOIN inventory i ON f.film_id = i.film_id JOIN rental r ON i.inventory_id = r.inventory_id GROUP BY f.film_id, f.title ORDER BY rental_cnt DESC, f.title ASC",
    },
    {
        "id": "sk03",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "Count the number of films in each film category name, ordered by film count descending",
        "gold_sql": "SELECT cat.name AS category_name, COUNT(fc.film_id) AS film_cnt FROM category cat JOIN film_category fc ON cat.category_id = fc.category_id GROUP BY cat.category_id, cat.name ORDER BY film_cnt DESC, cat.name ASC",
    },
    {
        "id": "sk04",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "List each actor full name (first_name and last_name) and how many films they appeared in, ordered by film count descending",
        "gold_sql": "SELECT a.first_name, a.last_name, COUNT(fa.film_id) AS film_cnt FROM actor a JOIN film_actor fa ON a.actor_id = fa.actor_id GROUP BY a.actor_id, a.first_name, a.last_name ORDER BY film_cnt DESC, a.actor_id ASC",
    },
    {
        "id": "sk05",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "Calculate total payment revenue processed by each staff member first_name and store_id",
        "gold_sql": "SELECT s.first_name, s.store_id, ROUND(SUM(p.amount), 2) AS total_rev FROM staff s JOIN payment p ON s.staff_id = p.staff_id GROUP BY s.staff_id, s.first_name, s.store_id ORDER BY total_rev DESC",
    },
    {
        "id": "sk06",
        "domain": "spider_sakila_16",
        "difficulty": "easy",
        "question": "List each film title and its spoken language name ordered by film_id",
        "gold_sql": "SELECT f.title, l.name AS language_name FROM film f JOIN language l ON f.language_id = l.language_id ORDER BY f.film_id ASC",
    },
    {
        "id": "sk07",
        "domain": "spider_sakila_16",
        "difficulty": "hard",
        "question": "Show each customer first_name, total rentals, and total payment amount, ordered by total payment descending",
        "gold_sql": "SELECT c.first_name, COUNT(DISTINCT r.rental_id) AS rental_cnt, ROUND(SUM(p.amount), 2) AS total_paid FROM customer c JOIN rental r ON c.customer_id = r.customer_id JOIN payment p ON r.rental_id = p.rental_id GROUP BY c.customer_id, c.first_name ORDER BY total_paid DESC, c.customer_id ASC",
    },
    {
        "id": "sk08",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "Count active customers (active = 1) per store_id and store city",
        "gold_sql": "SELECT st.store_id, ci.city, COUNT(c.customer_id) AS active_customers FROM store st JOIN address a ON st.address_id = a.address_id JOIN city ci ON a.city_id = ci.city_id JOIN customer c ON st.store_id = c.store_id WHERE c.active = 1 GROUP BY st.store_id, ci.city ORDER BY st.store_id ASC",
    },
    {
        "id": "sk09",
        "domain": "spider_sakila_16",
        "difficulty": "medium",
        "question": "Find average film replacement_cost per film category name, ordered by average cost descending",
        "gold_sql": "SELECT cat.name, ROUND(AVG(f.replacement_cost), 2) AS avg_cost FROM category cat JOIN film_category fc ON cat.category_id = fc.category_id JOIN film f ON fc.film_id = f.film_id GROUP BY cat.category_id, cat.name ORDER BY avg_cost DESC",
    },
    {
        "id": "sk10",
        "domain": "spider_sakila_16",
        "difficulty": "hard",
        "question": "List total payment amount collected per store city, ordered by total amount descending",
        "gold_sql": "SELECT ci.city, ROUND(SUM(p.amount), 2) AS total_amount FROM payment p JOIN staff s ON p.staff_id = s.staff_id JOIN store st ON s.store_id = st.store_id JOIN address a ON st.address_id = a.address_id JOIN city ci ON a.city_id = ci.city_id GROUP BY ci.city ORDER BY total_amount DESC",
    },
    {
        "id": "sk11",
        "domain": "spider_sakila_16",
        "difficulty": "hard",
        "question": "Find films with rental_rate greater than the average rental_rate of all films, returning title and rental_rate",
        "gold_sql": "SELECT title, rental_rate FROM film WHERE rental_rate > (SELECT AVG(rental_rate) FROM film) ORDER BY film_id ASC",
    },
    {
        "id": "sk12",
        "domain": "spider_sakila_16",
        "difficulty": "hard",
        "question": "Show each film category name and total payment revenue generated by rentals in that category",
        "gold_sql": "SELECT cat.name, ROUND(SUM(p.amount), 2) AS category_rev FROM payment p JOIN rental r ON p.rental_id = r.rental_id JOIN inventory i ON r.inventory_id = i.inventory_id JOIN film_category fc ON i.film_id = fc.film_id JOIN category cat ON fc.category_id = cat.category_id GROUP BY cat.category_id, cat.name ORDER BY category_rev DESC",
    },
]


def _normalize_cell(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    try:
        return round(float(str(val)), 2)
    except ValueError:
        return str(val).strip().lower()


def results_match(pred_rows: list[dict[str, Any]], gold_rows: list[dict[str, Any]]) -> bool:
    """Compare execution results ignoring column alias names and minor float rounding."""
    if len(pred_rows) != len(gold_rows):
        return False
    if not gold_rows:
        return True
    pred_tuples = sorted(
        tuple(_normalize_cell(v) for v in row.values()) for row in pred_rows
    )
    gold_tuples = sorted(
        tuple(_normalize_cell(v) for v in row.values()) for row in gold_rows
    )
    return pred_tuples == gold_tuples


def extract_sql_from_llm_output(text: str) -> str:
    """Extract clean SQL from LLM output (handles ```sql blocks or raw SQL)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    m = re.search(r"```(?:sql)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # Fallback: take from first SELECT or WITH
    m2 = re.search(r"((?:WITH|SELECT)\b.*)", text, flags=re.DOTALL | re.IGNORECASE)
    if m2:
        sql = m2.group(1).strip()
        # Trim trailing explanation after first semicolon if present
        if ";" in sql:
            sql = sql.split(";", 1)[0].strip() + ";"
        return sql
    return strip_sql_fences(text)


class LocalQwenSQLGenerator:
    """Real local Qwen3-8B SQL generator using HuggingFace Transformers on GPU."""

    def __init__(self, model_name: str = "Qwen/Qwen3-8B") -> None:
        self.model_name = model_name
        print(f"[LLM] Loading {model_name} from local cache ({os.environ.get('HF_HOME')})...")
        t0 = time.perf_counter()
        self.tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            model_name,
            torch_dtype=torch.bfloat16,
            device_map="auto",
            local_files_only=True,
        )
        self.model.eval()
        print(f"[LLM] Loaded {model_name} in {time.perf_counter() - t0:.1f}s.")
        self.last_prompt_tokens: int = 0

    def _infer(self, system_prompt: str, user_prompt: str, max_new_tokens: int = 256) -> str:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        try:
            prompt_text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )
        except TypeError:
            prompt_text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
        inputs = self.tokenizer(prompt_text, return_tensors="pt").to(self.model.device)
        self.last_prompt_tokens = int(inputs["input_ids"].shape[1])
        with torch.no_grad():
            outputs = self.model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                pad_token_id=self.tokenizer.eos_token_id,
            )
        gen_ids = outputs[0][inputs["input_ids"].shape[1] :]
        raw = self.tokenizer.decode(gen_ids, skip_special_tokens=True)
        return extract_sql_from_llm_output(raw)

    async def generate_sql(
        self,
        question: str,
        linked_ddl: str,
        golden_examples: list[dict[str, Any]],
    ) -> str:
        few_shot = "\n\n".join(
            f"Q: {ex['question']}\nSQL: {ex['sql']}" for ex in golden_examples
        )
        system = (
            "You are a senior SQL analytics engineer. "
            "Write ONE valid read-only SQLite-compatible SELECT SQL query strictly using the provided Schema DDL. "
            "Return ONLY the raw SQL query with no explanation. Use exact column and table names from the DDL."
        )
        user = (
            f"### Schema DDL\n{linked_ddl}\n\n"
            f"### Reference Golden SQL Examples\n{few_shot or 'None'}\n\n"
            f"### User Question\n{question}\n\n"
            "SQL:"
        )
        return self._infer(system, user)

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str:
        system = (
            "You are a senior SQL debugging engineer. "
            "Fix the failed SQL query strictly using the provided Schema DDL. "
            "Return ONLY ONE corrected read-only SQLite-compatible SELECT SQL query."
        )
        user = (
            f"### Schema DDL\n{linked_ddl}\n\n"
            f"### User Question\n{question}\n\n"
            f"### Failed SQL\n{failed_sql}\n\n"
            f"### Error Category: {error_category}\n"
            f"### Error Detail\n{error_message}\n\n"
            "Corrected SQL:"
        )
        return self._infer(system, user)


async def run_ablation() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "ablation_28tables.sqlite3"
        # Seed 28 tables (12 BI + 16 Spider sakila_1)
        conn = sqlite3.connect(db_file)
        conn.executescript((ROOT / "db/init/01_schema_and_seed.sql").read_text(encoding="utf-8"))
        conn.executescript(SAKILA_16_SQLITE_SQL)
        conn.commit()
        conn.close()

        url = f"sqlite+aiosqlite:///{db_file}"
        settings = Settings(_env_file=None, ADMIN_DATABASE_URL=url, READONLY_DATABASE_URL=url)
        mgr = DatabaseManager(settings)
        catalog = await SchemaCatalog.build_from_db(mgr)
        assert len(catalog.tables) == 28, f"Expected 28 tables, got {len(catalog.tables)}"

        linker = DynamicSchemaLinker(catalog)
        guard = SQLAstGuard(default_limit=200, max_limit=1000, dialect="sqlite")
        llm = LocalQwenSQLGenerator(model_name="Qwen/Qwen3-8B")
        full_ddl_28 = catalog.render_full_ddl(include_enums=False)

        agent = Text2SQLSelfHealingAgent(
            db_manager=mgr,
            schema_linker=linker,
            sql_guard=guard,
            sql_generator=llm,
            target_dialect="sqlite",
        )

        arm_a_ex = 0
        arm_b_ex = 0
        arm_c_ex = 0

        arm_a_tokens: list[int] = []
        arm_b_tokens: list[int] = []

        first_pass_errors = 0
        healed_exec_ok = 0
        healed_ex_ok = 0
        circuit_broken_total = 0

        records: list[dict[str, Any]] = []
        t_start = time.perf_counter()

        for idx, item in enumerate(BENCHMARK_32_QUERIES, 1):
            q = item["question"]
            gold_res = await mgr.execute_readonly(item["gold_sql"])

            # --- Arm A: Full 28-Table DDL baseline (no schema linking, no few-shot, no repair) ---
            sql_a = await llm.generate_sql(q, full_ddl_28, [])
            tok_a = llm.last_prompt_tokens
            arm_a_tokens.append(tok_a)
            ex_a = False
            err_a = None
            try:
                res_a = await mgr.execute_readonly(sql_a)
                ex_a = results_match(res_a.rows, gold_res.rows)
            except Exception as exc:
                err_a = str(exc)
            if ex_a:
                arm_a_ex += 1

            # --- Arm B: Dynamic Schema Linking only (Top-K=6 out of 28 + Enum + Golden SQL, 1-shot) ---
            link_res = linker.link(q, top_k_tables=6, top_k_golden=2, enable_fk_bridge=True, min_table_score=0.05)
            golden_dicts = [
                {"id": g.id, "question": g.question, "tables": g.tables, "sql": g.sql, "score": g.score}
                for g in link_res.golden_sql_examples
            ]
            sql_b = await llm.generate_sql(q, link_res.linked_ddl_context, golden_dicts)
            tok_b = llm.last_prompt_tokens
            arm_b_tokens.append(tok_b)
            ex_b = False
            err_b = None
            try:
                res_b = await mgr.execute_readonly(sql_b)
                ex_b = results_match(res_b.rows, gold_res.rows)
            except Exception as exc:
                err_b = str(exc)
            if ex_b:
                arm_b_ex += 1

            # --- Arm C: Full System (Dynamic Schema Linking + SQLGlot AST + LangGraph Self-Healing) ---
            res_c = await agent.run(q, max_retries=3, top_k_tables=6)
            ex_c = False
            if res_c.get("status") == "succeeded":
                ex_c = results_match(res_c.get("rows", []), gold_res.rows)
            if ex_c:
                arm_c_ex += 1

            retries = int(res_c.get("retry_count", 0))
            if retries > 0 or res_c.get("status") in {"circuit_broken", "max_retries_exceeded"}:
                first_pass_errors += 1
                if res_c.get("status") == "succeeded":
                    healed_exec_ok += 1
                    if ex_c:
                        healed_ex_ok += 1
                elif res_c.get("status") == "circuit_broken":
                    circuit_broken_total += 1

            print(
                f"[{idx:02d}/{len(BENCHMARK_32_QUERIES)}] {item['id']} | "
                f"Tok {tok_a}->{tok_b} | EX A={int(ex_a)} B={int(ex_b)} C={int(ex_c)} "
                f"(status={res_c.get('status')}, retries={retries})",
                flush=True,
            )

            records.append(
                {
                    "id": item["id"],
                    "domain": item["domain"],
                    "difficulty": item["difficulty"],
                    "question": q,
                    "arm_a": {"prompt_tokens": tok_a, "sql": sql_a, "ex": ex_a, "error": err_a},
                    "arm_b": {
                        "prompt_tokens": tok_b,
                        "linked_tables": link_res.linked_tables,
                        "sql": sql_b,
                        "ex": ex_b,
                        "error": err_b,
                    },
                    "arm_c": {
                        "status": res_c.get("status"),
                        "retry_count": retries,
                        "safe_sql": res_c.get("safe_sql"),
                        "ex": ex_c,
                        "error_category": res_c.get("error_category"),
                        "error_hash": res_c.get("error_hash"),
                        "trace": res_c.get("trace", []),
                    },
                }
            )

        await mgr.close()

    n = len(BENCHMARK_32_QUERIES)
    avg_tok_a = round(sum(arm_a_tokens) / n, 1)
    avg_tok_b = round(sum(arm_b_tokens) / n, 1)
    tok_red_pct = round((1.0 - avg_tok_b / avg_tok_a) * 100.0, 2)

    report = {
        "model": "Qwen/Qwen3-8B",
        "total_tables": 28,
        "total_queries": n,
        "elapsed_seconds": round(time.perf_counter() - t_start, 1),
        "summary": {
            "arm_a_full_ddl": {
                "ex_count": arm_a_ex,
                "ex_pct": round(arm_a_ex / n * 100.0, 2),
                "avg_prompt_tokens": avg_tok_a,
            },
            "arm_b_schema_linking": {
                "ex_count": arm_b_ex,
                "ex_pct": round(arm_b_ex / n * 100.0, 2),
                "avg_prompt_tokens": avg_tok_b,
                "prompt_token_reduction_pct": tok_red_pct,
                "ex_gain_pp_vs_a": round((arm_b_ex - arm_a_ex) / n * 100.0, 2),
            },
            "arm_c_full_self_healing": {
                "ex_count": arm_c_ex,
                "ex_pct": round(arm_c_ex / n * 100.0, 2),
                "ex_gain_pp_vs_a": round((arm_c_ex - arm_a_ex) / n * 100.0, 2),
                "first_pass_error_cases": first_pass_errors,
                "healed_execution_count": healed_exec_ok,
                "healed_execution_rate_pct": round(
                    healed_exec_ok / max(first_pass_errors, 1) * 100.0, 2
                ),
                "healed_ex_count": healed_ex_ok,
                "healed_ex_rate_pct": round(
                    healed_ex_ok / max(first_pass_errors, 1) * 100.0, 2
                ),
                "circuit_broken_count": circuit_broken_total,
            },
        },
        "records": records,
    }

    out_dir = ROOT / "eval" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "real_llm_ex_ablation.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    asyncio.run(run_ablation())
