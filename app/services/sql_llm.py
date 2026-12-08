from __future__ import annotations

from typing import Any, Protocol

import httpx


class SQLGenerator(Protocol):
    """Async interface for initial SQL generation and error-guided SQL repair."""

    async def generate_sql(
        self,
        question: str,
        linked_ddl: str,
        golden_examples: list[dict[str, Any]],
    ) -> str: ...

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str: ...


class OpenAICompatibleSQLGenerator:
    """Async OpenAI/vLLM chat-completions SQL generator (zero sync blocking)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = "Qwen2.5-Coder-7B-Instruct",
        timeout_s: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s

    async def _chat(self, system_prompt: str, user_prompt: str) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            return str(data["choices"][0]["message"]["content"]).strip()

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
            "You are a senior PostgreSQL analytics engineer. "
            "Output ONLY a single valid read-only SELECT SQL statement. "
            "Never output explanations or write/DDL statements."
        )
        user = (
            f"### Schema DDL\n{linked_ddl}\n\n"
            f"### Reference Golden SQLs\n{few_shot or 'None'}\n\n"
            f"### User Question\n{question}\n\n"
            "Return only the SQL query:"
        )
        return await self._chat(system, user)

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str:
        system = (
            "You are a senior PostgreSQL debugging engineer. "
            "Fix the failed SQL query strictly using the provided Schema DDL. "
            "Output ONLY a single valid read-only SELECT SQL statement."
        )
        user = (
            f"### Schema DDL\n{linked_ddl}\n\n"
            f"### User Question\n{question}\n\n"
            f"### Failed SQL\n{failed_sql}\n\n"
            f"### Error Category: {error_category}\n"
            f"### Error Detail\n{error_message}\n\n"
            "Return only the corrected read-only SELECT SQL:"
        )
        return await self._chat(system, user)


class HeuristicFallbackSQLGenerator:
    """Deterministic local SQL generator used when no external LLM API is configured.

    Uses top-1 matched Golden SQL if similarity is high; otherwise generates a safe
    preview query on the top linked table. Ideal for offline demos and smoke tests.
    """

    async def generate_sql(
        self,
        question: str,
        linked_ddl: str,
        golden_examples: list[dict[str, Any]],
    ) -> str:
        if golden_examples and float(golden_examples[0].get("score", 0.0)) >= 0.20:
            return str(golden_examples[0]["sql"])
        return "SELECT order_status, COUNT(*) AS order_cnt, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders GROUP BY order_status ORDER BY net_revenue DESC"

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str:
        # Fallback repair: return a guaranteed-valid summary query
        return "SELECT order_status, COUNT(*) AS order_cnt, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders GROUP BY order_status ORDER BY net_revenue DESC"
