#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""별도 프로세스의 공개 API가 강제 종료된 게시를 복구하는지 검증한다."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENV = {
    "PATH": os.environ.get("PATH", ""),
    "SCHEDULER_ENABLED": "false",
    "TZ": "Asia/Seoul",
    "PYTHONPATH": str(ROOT),
    "KRX_ID": "",
    "KRX_PW": "",
}

ISOLATION = r'''
import socket
from datetime import datetime

def block_network(*args, **kwargs):
    raise OSError("network disabled in publication integration test")

socket.socket.connect = block_network
socket.socket.connect_ex = block_network
socket.getaddrinfo = block_network

class FixedTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 1, 17, 10, tzinfo=tz)
'''

WRITER = ISOLATION + r'''
import os, sys, signal
from datetime import date
from types import SimpleNamespace
import pandas as pd
import engine.screener, engine.vcp_ai_analyzer, engine.collectors
import pykrx.stock
from scripts import init_data
from services import result_publication as publication
from services import common_update_ai_analysis_service as ai_storage
mode, root, score, kill_after = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
data_dir = os.path.join(root, 'data')
init_data.BASE_DIR = root
init_data.datetime = FixedTime
ai_storage.datetime = FixedTime
class Screener:
    def __init__(self, target_date=None): pass
    def run_screening(self, max_stocks=600, **kwargs):
        return pd.DataFrame([{'ticker':'005930','name':'test','market':'KOSPI','score':score,'entry_price':70000,'contraction_ratio':0.6,'foreign_net_5d':100,'inst_net_5d':200,'vcp_score':8,'is_vcp':True}])
class Analyzer:
    async def analyze_batch(self, signals):
        return {'005930':{'ticker':'005930','gemini_recommendation':{'action':'BUY' if score > 70 else 'HOLD','confidence':score,'reason':'deterministic test reason'}}}
class News:
    def __init__(self, *args, **kwargs): pass
    async def get_stock_news(self,*args,**kwargs): return []
engine.screener.SmartMoneyScreener = Screener
engine.vcp_ai_analyzer.get_vcp_analyzer = Analyzer
engine.collectors.EnhancedNewsCollector = News
pykrx.stock.get_index_ohlcv = lambda *args, **kwargs: pd.DataFrame()
if kill_after:
    replace = publication.os.replace
    count = [0]
    targets = {'signals_log.csv','vcp_signals_latest.json','kr_ai_analysis.json','ai_analysis_results.json','ai_analysis_results_20261201.json','kr_ai_analysis_20261201.json','jongga_v2_latest.json','jongga_v2_results_20261201.json'}
    def interrupted(src, dst):
        result = replace(src,dst)
        if os.path.basename(dst) in targets:
            count[0] += 1
            if count[0] == kill_after:
                os.kill(os.getpid(), signal.SIGKILL)
        return result
    publication.os.replace = interrupted
if mode == 'vcp':
    assert init_data.create_signals_log('2026-12-01', run_ai=True)
else:
    from engine.generator_result_storage import save_result_to_json
    class Stock:
        def to_dict(self): return {'stock_code':'005930','score':score,'grade':'A','ai_reason':f'reason-{score}'}
    result = SimpleNamespace(date=date(2026,12,1),total_candidates=1,filtered_count=1,signals=[Stock()],by_grade={},by_market={},processing_time_ms=0,market_status={},market_summary='',trending_themes=[],input_quality=None)
    save_result_to_json(result, data_dir)
'''

READER = ISOLATION + r'''
import json, logging, os, sys
import pandas as pd
from flask import Flask, Blueprint
from app.routes.kr_market_data_signals_routes import _register_signals_route
from app.routes.kr_market_data_jongga_routes import _register_jongga_latest_routes
from app.routes import kr_market_vcp_signal_helpers as h
from services.kr_market_vcp_payload_service import build_vcp_signals_payload
from services.kr_market_jongga_payload_latest import build_jongga_latest_payload
from services.kr_market_data_cache_core import load_csv_file
from services import kr_market_vcp_payload_service, kr_market_jongga_payload_latest
kr_market_vcp_payload_service.datetime = FixedTime
kr_market_jongga_payload_latest.datetime = FixedTime
root, mode = sys.argv[1:]
data = os.path.join(root,'data')
def load_json(name, **kwargs):
    path=os.path.join(data,name)
    return json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
def load_csv(name, **kwargs):
    return load_csv_file(data, name, **kwargs)
app=Flask(__name__); bp=Blueprint('probe',__name__); logger=logging.getLogger('probe')
if mode == 'vcp':
    deps={'build_vcp_signals_payload':build_vcp_signals_payload,'load_csv_file':load_csv,'load_json_file':load_json,'filter_signals_dataframe_by_date':h._filter_signals_dataframe_by_date,'build_vcp_signals_from_dataframe':h._build_vcp_signals_from_dataframe,'apply_latest_prices_to_jongga_signals':lambda signals, prices:0,'sort_and_limit_vcp_signals':h._sort_and_limit_vcp_signals,'build_ai_data_map':h._build_ai_data_map,'merge_legacy_ai_fields_into_map':h._merge_legacy_ai_fields_into_map,'merge_ai_data_into_vcp_signals':h._merge_ai_data_into_vcp_signals,'data_dir_getter':lambda:data}
    _register_signals_route(bp,logger=logger,deps=deps,load_latest_vcp_price_map_fn=lambda:{},count_total_scanned_stocks_fn=lambda _:1)
    path='/signals?date=2026-12-01'
else:
    _register_jongga_latest_routes(bp,logger=logger,data_dir_getter=lambda:data,load_json_file=load_json,load_csv_file=load_csv,get_data_path=lambda name:os.path.join(data,name),build_jongga_latest_payload=build_jongga_latest_payload,recalculate_jongga_grades=lambda data:False,sort_jongga_signals=lambda signals:None,normalize_jongga_signals_for_frontend=lambda signals:None,apply_latest_prices_to_jongga_signals=lambda signals, prices:0,load_latest_vcp_price_map=lambda:{})
    path='/jongga-v2/latest'
app.register_blueprint(bp)
r=app.test_client().get(path)
print(json.dumps({'status':r.status_code,'body':r.get_json()},ensure_ascii=False))
'''

@pytest.mark.parametrize(
    ("mode", "kill_after"),
    [("jongga", 1), ("jongga", 2)] + [("vcp", step) for step in range(1, 7)],
)
def test_sigkill_first_api_read_is_consistent(tmp_path: Path, mode: str, kill_after: int) -> None:
    (tmp_path / "data").mkdir()
    writer = [sys.executable, "-c", WRITER, mode, str(tmp_path)]
    options = dict(cwd=tmp_path, env=ENV, capture_output=True, text=True, timeout=30)
    initial = subprocess.run([*writer, "60", "0"], **options)
    assert initial.returncode == 0, initial.stderr
    killed = subprocess.run([*writer, "90", str(kill_after)], **options)
    assert killed.returncode == -signal.SIGKILL, (killed.returncode,killed.stdout,killed.stderr)
    result = subprocess.run([sys.executable, "-c", READER, str(tmp_path), mode], **options)
    assert result.returncode==0, result.stderr
    response=json.loads(result.stdout.strip().splitlines()[-1])
    assert response['status']==200, (response, result.stderr)
    body=response['body']
    assert not body.get('publication_conflict'), body
    assert body['signals'][0]['score']==90, body
    if mode == 'vcp':
        assert body['signal_date']=='2026-12-01'
        assert body['signals'][0].get('gemini_recommendation', {}).get('action')=='BUY', body
        latest=json.loads((tmp_path/'data'/'vcp_signals_latest.json').read_text())
        assert latest['signals'][0]['score']==90
    else:
        assert body['signals'][0]['ai_reason']=='reason-90'
        latest=json.loads((tmp_path/'data'/'jongga_v2_latest.json').read_text())
        dated=json.loads((tmp_path/'data'/'jongga_v2_results_20261201.json').read_text())
        assert latest['signals']==dated['signals']
