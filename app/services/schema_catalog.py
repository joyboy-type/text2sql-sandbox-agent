from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db.session import DatabaseManager

# Business semantics & bilingual aliases per table to bridge Chinese/English BI questions
TABLE_BUSINESS_DESCRIPTIONS: dict[str, str] = {
    "regions": "大区与地理区域维度表（华东 East China、华北 North China、华南 South China、西南 Southwest China、华中 Central China）",
    "customers": "客户/用户主表，包含客户姓名、城市、所属大区、会员等级(VIP/Gold/Silver/Regular)、获客渠道、注册时间",
    "merchants": "商家/店铺维度表，包含商家名称、商家等级(Flagship/Brand/Standard)、评分、佣金比例",
    "categories": "商品品类维度表，包含一级类目与二级品类名称（电子产品/手机/音频/家电/服饰/咖啡）",
    "products": "商品 SKU 主表，包含商品名称、售价(unit_price)、成本价(cost_price)、毛利计算基础、库存状态",
    "orders": "订单主表，包含订单号、下单客户、订单状态(Completed/Refunded/Cancelled/Shipped)、下单日期、总金额、折扣、净销售额(net_amount/GMV)、销售渠道(App/MiniProgram/Web/LiveStream)",
    "order_items": "订单明细表，连接订单与商品，记录商品购买数量(quantity/销量)、单价与小计金额(subtotal/销售总额)",
    "payments": "支付流水表，记录支付方式(Alipay/WeChatPay/CreditCard/BankTransfer)、支付状态(Succeeded/Failed/Refunded)、实付金额与支付时间",
    "shipments": "物流发货表，记录承运商(SFExpress/JDLogistics/YTO/ZTO)、发货仓库城市、物流状态(Delivered/InTransit/Returned)、运费",
    "refunds": "售后退款表，记录退款原因(DamagedInTransit/SizeMismatch/QualityIssue)、退款金额、审核状态(Approved/Pending/Rejected)",
    "marketing_campaigns": "营销活动表，记录活动名称、投放渠道(Douyin/Xiaohongshu/SearchAds/Email)、预算(budget)、起止日期与活动状态",
    "campaign_attributions": "营销归因表，连接营销活动与成交订单，记录归因收入(attributed_revenue)、触点类型(FirstClick/LastClick/Assisted)用于 ROI 分析",
}

# Bilingual value alias dictionary to ground natural language terms to exact DB enum literals
ENUM_VALUE_ALIASES: dict[str, dict[str, list[str]]] = {
    "regions.region_name": {
        "East China": ["华东", "华东区", "east china"],
        "North China": ["华北", "华北区", "north china"],
        "South China": ["华南", "华南区", "south china"],
        "Southwest China": ["西南", "西南区", "southwest"],
        "Central China": ["华中", "华中区", "central china"],
    },
    "orders.order_status": {
        "Completed": ["已完成", "成交", "完成订单", "completed"],
        "Refunded": ["已退款", "退款订单", "refunded"],
        "Cancelled": ["已取消", "取消订单", "cancelled"],
        "Shipped": ["已发货", "运输中订单", "shipped"],
    },
    "orders.sales_channel": {
        "App": ["app", "客户端", "移动端"],
        "MiniProgram": ["小程序", "微信端", "miniprogram"],
        "Web": ["网页", "官网", "pc端", "web"],
        "LiveStream": ["直播", "直播间", "livestream"],
    },
    "customers.membership_tier": {
        "VIP": ["vip", "黑金", "高价值会员"],
        "Gold": ["黄金", "金牌", "gold"],
        "Silver": ["白银", "银牌", "silver"],
        "Regular": ["普通", "常规会员", "regular"],
    },
    "payments.payment_method": {
        "Alipay": ["支付宝", "alipay"],
        "WeChatPay": ["微信支付", "微信", "wechatpay"],
        "CreditCard": ["信用卡", "creditcard"],
        "BankTransfer": ["银行转账", "对公转账", "banktransfer"],
    },
    "shipments.carrier": {
        "SFExpress": ["顺丰", "sf", "sfexpress"],
        "JDLogistics": ["京东物流", "京东", "jdlogistics"],
        "YTO": ["圆通", "yto"],
        "ZTO": ["中通", "zto"],
    },
    "marketing_campaigns.channel": {
        "Douyin": ["抖音", "douyin"],
        "Xiaohongshu": ["小红书", "xiaohongshu"],
        "SearchAds": ["搜索广告", "sem", "searchads"],
        "Email": ["邮件", "edm", "email"],
    },
}

# Candidate low-cardinality enum columns to auto-mine from DB
LOW_CARDINALITY_CANDIDATES: dict[str, list[str]] = {
    "regions": ["region_code", "region_name"],
    "customers": ["membership_tier", "acquisition_channel", "city"],
    "merchants": ["merchant_tier"],
    "categories": ["parent_category", "category_name"],
    "products": ["product_status"],
    "orders": ["order_status", "sales_channel"],
    "payments": ["payment_method", "payment_status"],
    "shipments": ["carrier", "ship_status", "warehouse_city"],
    "refunds": ["refund_reason", "refund_status"],
    "marketing_campaigns": ["channel", "campaign_status"],
    "campaign_attributions": ["touchpoint_type"],
}


@dataclass
class TableProfile:
    table_name: str
    description: str
    columns: list[dict[str, Any]]
    primary_key: list[str]
    foreign_keys: list[dict[str, Any]]
    enum_values: dict[str, list[str]] = field(default_factory=dict)

    def to_ddl(self, include_enums: bool = True) -> str:
        col_lines: list[str] = []
        pk_set = set(self.primary_key)
        for col in self.columns:
            parts = [f"  {col['name']} {col['type']}"]
            if col["name"] in pk_set:
                parts.append("PRIMARY KEY")
            elif not col.get("nullable", True):
                parts.append("NOT NULL")
            if include_enums and col["name"] in self.enum_values:
                vals = ", ".join(repr(v) for v in self.enum_values[col["name"]])
                parts.append(f"-- values: [{vals}]")
            col_lines.append(" ".join(parts))

        for fk in self.foreign_keys:
            src = ", ".join(fk["columns"])
            ref_tbl = fk["referred_table"]
            ref_cols = ", ".join(fk["referred_columns"])
            col_lines.append(f"  FOREIGN KEY ({src}) REFERENCES {ref_tbl}({ref_cols})")

        body = ",\n".join(col_lines)
        header = f"-- Table: {self.table_name} | {self.description}\n"
        return f"{header}CREATE TABLE {self.table_name} (\n{body}\n);"


@dataclass(frozen=True)
class GoldenSQLExample:
    id: str
    question: str
    question_en: str
    tables: list[str]
    sql: str


class SchemaCatalog:
    """Extracts live multi-table DDL, mines column enum dictionaries, and loads Golden SQLs."""

    def __init__(
        self,
        tables: dict[str, TableProfile],
        golden_sqls: list[GoldenSQLExample],
    ) -> None:
        self.tables = tables
        self.golden_sqls = golden_sqls

    @classmethod
    async def build_from_db(
        cls,
        db_manager: DatabaseManager,
        golden_sql_path: Path | None = None,
        max_enum_cardinality: int = 12,
    ) -> SchemaCatalog:
        table_names = await db_manager.list_tables()
        profiles: dict[str, TableProfile] = {}

        for tbl in table_names:
            meta = await db_manager.get_table_schema(tbl)
            enum_values: dict[str, list[str]] = {}
            for col in LOW_CARDINALITY_CANDIDATES.get(tbl, []):
                res = await db_manager.execute_readonly(
                    f"SELECT DISTINCT {col} AS val FROM {tbl} "
                    f"WHERE {col} IS NOT NULL ORDER BY {col} LIMIT {max_enum_cardinality}"
                )
                vals = [str(r["val"]) for r in res.rows]
                if vals:
                    enum_values[col] = vals

            profiles[tbl] = TableProfile(
                table_name=tbl,
                description=TABLE_BUSINESS_DESCRIPTIONS.get(tbl, f"Table {tbl}"),
                columns=meta["columns"],
                primary_key=meta["primary_key"],
                foreign_keys=meta["foreign_keys"],
                enum_values=enum_values,
            )

        sql_file = golden_sql_path or (
            Path(__file__).resolve().parent.parent / "data" / "golden_sql.json"
        )
        raw_examples = json.loads(sql_file.read_text(encoding="utf-8"))
        golden_sqls = [GoldenSQLExample(**item) for item in raw_examples]
        return cls(tables=profiles, golden_sqls=golden_sqls)

    def render_full_ddl(self, include_enums: bool = True) -> str:
        return "\n\n".join(
            self.tables[name].to_ddl(include_enums=include_enums)
            for name in sorted(self.tables.keys())
        )

    def render_subset_ddl(
        self, table_names: list[str], include_enums: bool = True
    ) -> str:
        return "\n\n".join(
            self.tables[name].to_ddl(include_enums=include_enums)
            for name in table_names
            if name in self.tables
        )
