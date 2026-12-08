-- Auto-generated PostgreSQL DDL from official Spider benchmark: sakila_1

CREATE SCHEMA IF NOT EXISTS spider_sakila_1;

SET search_path TO spider_sakila_1;

CREATE TABLE IF NOT EXISTS "actor" (
    "actor_id" NUMERIC PRIMARY KEY,
    "first_name" TEXT,
    "last_name" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "address" (
    "address_id" NUMERIC PRIMARY KEY,
    "address" TEXT,
    "address2" TEXT,
    "district" TEXT,
    "city_id" NUMERIC,
    "postal_code" TEXT,
    "phone" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "category" (
    "category_id" NUMERIC PRIMARY KEY,
    "name" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "city" (
    "city_id" NUMERIC PRIMARY KEY,
    "city" TEXT,
    "country_id" NUMERIC,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "country" (
    "country_id" NUMERIC PRIMARY KEY,
    "country" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "customer" (
    "customer_id" NUMERIC PRIMARY KEY,
    "store_id" NUMERIC,
    "first_name" TEXT,
    "last_name" TEXT,
    "email" TEXT,
    "address_id" NUMERIC,
    "active" BOOLEAN,
    "create_date" TIMESTAMP,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "film" (
    "film_id" NUMERIC PRIMARY KEY,
    "title" TEXT,
    "description" TEXT,
    "release_year" TIMESTAMP,
    "language_id" NUMERIC,
    "original_language_id" NUMERIC,
    "rental_duration" NUMERIC,
    "rental_rate" NUMERIC,
    "length" NUMERIC,
    "replacement_cost" NUMERIC,
    "rating" TEXT,
    "special_features" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "film_actor" (
    "actor_id" NUMERIC PRIMARY KEY,
    "film_id" NUMERIC,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "film_category" (
    "film_id" NUMERIC PRIMARY KEY,
    "category_id" NUMERIC,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "film_text" (
    "film_id" NUMERIC PRIMARY KEY,
    "title" TEXT,
    "description" TEXT
);

CREATE TABLE IF NOT EXISTS "inventory" (
    "inventory_id" NUMERIC PRIMARY KEY,
    "film_id" NUMERIC,
    "store_id" NUMERIC,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "language" (
    "language_id" NUMERIC PRIMARY KEY,
    "name" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "payment" (
    "payment_id" NUMERIC PRIMARY KEY,
    "customer_id" NUMERIC,
    "staff_id" NUMERIC,
    "rental_id" NUMERIC,
    "amount" NUMERIC,
    "payment_date" TIMESTAMP,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "rental" (
    "rental_id" NUMERIC PRIMARY KEY,
    "rental_date" TIMESTAMP,
    "inventory_id" NUMERIC,
    "customer_id" NUMERIC,
    "return_date" TIMESTAMP,
    "staff_id" NUMERIC,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "staff" (
    "staff_id" NUMERIC PRIMARY KEY,
    "first_name" TEXT,
    "last_name" TEXT,
    "address_id" NUMERIC,
    "picture" TEXT,
    "email" TEXT,
    "store_id" NUMERIC,
    "active" BOOLEAN,
    "username" TEXT,
    "password" TEXT,
    "last_update" TIMESTAMP
);

CREATE TABLE IF NOT EXISTS "store" (
    "store_id" NUMERIC PRIMARY KEY,
    "manager_staff_id" NUMERIC,
    "address_id" NUMERIC,
    "last_update" TIMESTAMP
);

GRANT USAGE ON SCHEMA spider_sakila_1 TO text2sql_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA spider_sakila_1 TO text2sql_readonly;