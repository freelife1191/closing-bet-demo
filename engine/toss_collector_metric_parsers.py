#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Engine - Toss Collector Metric Parsers
"""

from __future__ import annotations

from typing import Any

from engine.investor_personal_flow import personal_flow_details

from engine.toss_collector_numeric_helpers import optional_volume, to_float


def parse_investor_trend(data: dict[str, Any] | None, days: int) -> dict[str, Any] | None:
    if not data:
        return None

    result = data.get("result", {})
    if not isinstance(result, dict):
        result = {}

    trends = result.get("body", [])
    if not isinstance(trends, list) or not trends:
        legacy_trends = data.get("trends", [])
        trends = legacy_trends if isinstance(legacy_trends, list) else []

    # [INFRA-109] 빈 수량은 그날만 결측이다. 합계는 값 있는 날의 합이고, 다섯 날 모두 비면 None 이다
    foreign_sum: float | None = None
    institution_sum: float | None = None
    # [FE-048] 합계에 들어간 날 수. 5 미만이면 화면이 「(N일)」로 알린다
    foreign_days = 0
    institution_days = 0
    individual_sum = 0.0
    # 종가 없는 행은 details 에서도 뺀다. 남기면 정규화기가 그 행을 1일 순매수 None 으로 읽는다
    priced_rows: list[dict[str, Any]] = []
    for item in trends:
        if not isinstance(item, dict):
            continue

        close = to_float(item.get("close", 0))
        if close == 0:
            continue

        priced_rows.append(item)
        foreign = optional_volume(item.get("netForeignerBuyVolume"))
        if foreign is not None:
            foreign_sum = (foreign_sum or 0.0) + foreign * close
            foreign_days += 1
        institution = optional_volume(item.get("netInstitutionBuyVolume"))
        if institution is not None:
            institution_sum = (institution_sum or 0.0) + institution * close
            institution_days += 1
        individual_sum += to_float(item.get("netIndividualsBuyVolume", 0)) * close

    # [VCP-055] 200 빈 응답·오류 JSON 은 결측이다. 순매수 0 으로 돌려주면 호출자가 폴백하지 않고 저장한다
    if not priced_rows:
        return None

    personal = personal_flow_details(trends, price_key="close") if days == 5 else []
    if days == 5:
        individual_sum = sum(item["netIndividualsBuyVolume"] for item in personal) if personal else None
    return {
        "individual_schema": 1 if personal else 0,
        "individual_details": personal,
        "foreign": foreign_sum,
        "institution": institution_sum,
        "foreign_days": foreign_days,
        "institution_days": institution_days,
        "individual": individual_sum,
        "days": days,
        "details": priced_rows,
    }


def _extract_latest_and_quarterly(
    table: list[dict[str, Any]],
    *,
    value_key: str,
) -> tuple[Any, list[dict[str, Any]], str | None]:
    if not table:
        return 0, [], None

    latest = table[-1]
    latest_value = latest.get(value_key, 0) if isinstance(latest, dict) else 0
    period = latest.get("period") if isinstance(latest, dict) and latest.get(value_key) is not None else None
    period = period.strip() if isinstance(period, str) else None
    period = period if period and len(period) <= 64 else None
    quarterly = []
    for item in table[-4:]:
        if not isinstance(item, dict):
            continue
        quarterly.append(
            {
                "period": item.get("period"),
                "value": item.get(value_key, 0),
            }
        )
    return latest_value, quarterly, period


def parse_financials(
    revenue_data: dict[str, Any] | None,
    operating_data: dict[str, Any] | None,
) -> dict[str, Any]:
    result = {
        "revenue": 0,
        "operating_profit": 0,
        "net_income": 0,
        "revenue_period": None,
        "operating_profit_period": None,
        "net_income_period": None,
        "revenue_quarterly": [],
        "operating_quarterly": [],
        "net_income_quarterly": [],
    }

    if revenue_data:
        revenue_result = revenue_data.get("result", {})
        if isinstance(revenue_result, dict):
            revenue_table = revenue_result.get("table", [])
            if isinstance(revenue_table, list):
                revenue_latest, revenue_quarterly, revenue_period = _extract_latest_and_quarterly(
                    revenue_table,
                    value_key="revenueKrw",
                )
                net_income_latest, net_income_quarterly, net_income_period = _extract_latest_and_quarterly(
                    revenue_table,
                    value_key="netProfitKrw",
                )
                result["revenue_period"] = revenue_period
                result["net_income_period"] = net_income_period
                result["revenue"] = revenue_latest
                result["net_income"] = net_income_latest
                result["revenue_quarterly"] = revenue_quarterly
                result["net_income_quarterly"] = net_income_quarterly

    if operating_data:
        operating_result = operating_data.get("result", {})
        if isinstance(operating_result, dict):
            operating_table = operating_result.get("table", [])
            if isinstance(operating_table, list):
                op_latest, op_quarterly, operating_period = _extract_latest_and_quarterly(
                    operating_table,
                    value_key="operatingIncomeKrw",
                )
                result["operating_profit_period"] = operating_period
                result["operating_profit"] = op_latest
                result["operating_quarterly"] = op_quarterly

    return result
