#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import logging
import json
from datetime import datetime
from pathlib import Path
from flask import Flask, Blueprint
import pytest
from app.routes.kr_market_data_ai_routes import _register_ai_analysis_route
from services.kr_market_ai_payload_service import build_ai_analysis_payload_for_target_date, build_latest_ai_analysis_payload
from services.vcp_publication import vcp_ai_publication_fingerprints


@pytest.mark.parametrize('value', ['../../../package','../../secret','2026-02-30','20260230','','２０２６-０２-１１','2026-02-11/../../../package'])
def test_invalid_analysis_date_rejected_before_any_loader(value):
    calls=[]
    def loader(*args,**kwargs):
        calls.append(args)
        return {'secret':'synthetic-only'}
    app=Flask(__name__);bp=Blueprint('test_ai_dates',__name__)
    _register_ai_analysis_route(bp,logger=logging.getLogger('test'),deps={
        'build_ai_analysis_payload_for_target_date':build_ai_analysis_payload_for_target_date,
        'load_json_file':loader,'build_ai_signals_from_jongga_results':lambda *a,**k:[],
        'normalize_ai_payload_tickers':lambda p:p,
        'build_latest_ai_analysis_payload':lambda **k:loader(),
        'should_use_jongga_ai_payload':lambda *a:False,'format_signal_date':str,
    });app.register_blueprint(bp,url_prefix='/api/kr')
    response=app.test_client().get('/api/kr/ai-analysis',query_string={'date':value})
    assert response.status_code==400
    assert calls==[] and 'secret' not in response.get_data(as_text=True)


@pytest.mark.parametrize('value',['2026-02-11','20260211'])
def test_valid_analysis_date_uses_only_fixed_basenames(value):
    calls=[]
    def loader(name,**kwargs):calls.append(name);return {}
    payload=build_ai_analysis_payload_for_target_date(value,loader,lambda *a,**k:[],lambda p:p,logging.getLogger('test'),now=datetime(2026,9,21))
    assert calls==['jongga_v2_results_20260211.json','kr_ai_analysis_20260211.json','ai_analysis_results_20260211.json']
    assert payload['signal_date']=='2026-02-11'


@pytest.mark.parametrize("query", [{}, {"date": "2026-12-01"}])
def test_ai_analysis_api_excludes_inconsistent_vcp_publication(tmp_path: Path, query: dict[str, str]) -> None:
    day = "2026-12-01"
    signal = {"ticker": "005930", "gpt_recommendation": {"action": "BUY", "reason": "published"}}
    payload = json.dumps({"signal_date": day, "signals": [signal]})
    paths = {name: payload for name in ("kr_ai_analysis.json", "kr_ai_analysis_20261201.json")}
    for name, content in paths.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    latest_vcp = {"date": day, "signals": [signal], "publication_ai_fingerprints": vcp_ai_publication_fingerprints(str(tmp_path), day, paths)}
    (tmp_path / "vcp_signals_latest.json").write_text(json.dumps(latest_vcp), encoding="utf-8")

    def loader(name, **kwargs):
        path = tmp_path / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    app = Flask(__name__)
    bp = Blueprint("test_ai_publication", __name__)
    _register_ai_analysis_route(bp, logger=logging.getLogger("test"), deps={
        "build_ai_analysis_payload_for_target_date": build_ai_analysis_payload_for_target_date,
        "build_latest_ai_analysis_payload": build_latest_ai_analysis_payload,
        "data_dir_getter": lambda: str(tmp_path),
        "load_json_file": loader,
        "build_ai_signals_from_jongga_results": lambda *args, **kwargs: [],
        "normalize_ai_payload_tickers": lambda data: data,
        "should_use_jongga_ai_payload": lambda *args: False,
        "format_signal_date": str,
    })
    app.register_blueprint(bp)
    client = app.test_client()

    assert client.get("/ai-analysis", query_string=query).get_json()["signals"] == [signal]
    for name in paths:
        (tmp_path / name).write_text(payload.replace("published", "unverified"), encoding="utf-8")
    result = client.get("/ai-analysis", query_string=query)

    assert result.status_code == 200
    assert result.get_json()["signals"] == []
    assert result.get_json()["publication_conflict"] is True
