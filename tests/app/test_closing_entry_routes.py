#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import fcntl
import logging
import threading

import pytest
from flask import Blueprint, Flask, g

from app.routes.common_route_context import CommonRouteContext
from app.routes.common_update_routes import register_common_update_routes
from app.routes.kr_market_data_signals_routes import _register_vcp_run_route
from app.routes.kr_market_jongga_execution_routes import _register_jongga_run_status_routes


@pytest.mark.parametrize('background', [True, False])
def test_failed_vcp_reanalysis_refuses_scheduler_claim(tmp_path, monkeypatch, background):
    import pandas as pd
    import app.routes.kr_market_data_signals_routes as routes

    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    monkeypatch.setattr(routes, 'get_scheduler_runtime_status', lambda **_: {'is_data_scheduling_running': True})
    calls = []
    app = Flask(__name__)
    blueprint = Blueprint('test_reanalysis_scheduler', __name__)
    routes._register_vcp_reanalyze_route(
        blueprint, logger=logging.getLogger(__name__), vcp_status={}, data_dir_getter=lambda: str(tmp_path),
        load_csv_file=lambda *args, **kwargs: pd.DataFrame({'ticker': ['005930']}),
        get_data_path=lambda name: str(tmp_path / name), validate_vcp_reanalysis_source_frame=lambda _: (None, None),
        execute_vcp_failed_ai_reanalysis=lambda **_: calls.append('execute'), update_vcp_ai_cache_files=lambda *_: 0,
    )
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    response = app.test_client().post('/signals/reanalyze-failed-ai', json={'background': background})
    assert response.status_code == 409
    assert calls == []


@pytest.mark.parametrize('background', [True, False])
def test_failed_vcp_reanalysis_claims_shared_status_without_holding_lock(tmp_path, monkeypatch, background):
    import pandas as pd
    import app.routes.kr_market_data_signals_routes as routes
    from services.file_backed_status import FileBackedStatus
    from services.scheduler_runtime_status_service import closing_entry_lock, manual_work_running

    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    status = FileBackedStatus(str(tmp_path / 'vcp_status.json'), {'running': False})
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def execute(**_):
        started.set()
        release.wait(3)
        finished.set()
        return 200, {'status': 'success'}

    app = Flask(__name__)
    blueprint = Blueprint('test_reanalysis_running', __name__)
    routes._register_vcp_reanalyze_route(
        blueprint, logger=logging.getLogger(__name__), vcp_status=status, data_dir_getter=lambda: str(tmp_path),
        load_csv_file=lambda *args, **kwargs: pd.DataFrame({'ticker': ['005930']}),
        get_data_path=lambda name: str(tmp_path / name), validate_vcp_reanalysis_source_frame=lambda _: (None, None),
        execute_vcp_failed_ai_reanalysis=execute, update_vcp_ai_cache_files=lambda *_: 0,
    )
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    responses = []
    thread = threading.Thread(target=lambda: responses.append(
        app.test_client().post('/signals/reanalyze-failed-ai', json={'background': background}).status_code
    ))
    thread.start()
    try:
        assert started.wait(2)
        with closing_entry_lock(str(tmp_path)):
            assert manual_work_running(str(tmp_path))
        assert status.get('running') is True
    finally:
        release.set()
        thread.join(3)
        assert finished.wait(2)
    assert responses == ([202] if background else [200])


@pytest.mark.parametrize('background', [True, False])
def test_failed_vcp_reanalysis_observes_competing_scheduler_claim(tmp_path, monkeypatch, background):
    import json
    import pandas as pd
    import app.routes.kr_market_data_signals_routes as routes
    from services.file_backed_status import FileBackedStatus
    from services.scheduler_runtime_status_service import closing_entry_lock

    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    status = FileBackedStatus(str(tmp_path / 'vcp_status.json'), {'running': False})
    calls = []
    app = Flask(__name__)
    blueprint = Blueprint('test_reanalysis_race', __name__)
    routes._register_vcp_reanalyze_route(
        blueprint, logger=logging.getLogger(__name__), vcp_status=status, data_dir_getter=lambda: str(tmp_path),
        load_csv_file=lambda *args, **kwargs: pd.DataFrame({'ticker': ['005930']}),
        get_data_path=lambda name: str(tmp_path / name), validate_vcp_reanalysis_source_frame=lambda _: (None, None),
        execute_vcp_failed_ai_reanalysis=lambda **_: calls.append('execute'), update_vcp_ai_cache_files=lambda *_: 0,
    )
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    started = threading.Event()
    responses = []

    def request_start():
        started.set()
        responses.append(app.test_client().post('/signals/reanalyze-failed-ai', json={'background': background}).status_code)

    with closing_entry_lock(str(tmp_path)):
        thread = threading.Thread(target=request_start)
        thread.start()
        assert started.wait(2)
        (tmp_path / 'scheduler_runtime_status.json').write_text(
            json.dumps({'is_data_scheduling_running': True}), encoding='utf-8'
        )
    thread.join(3)
    assert not thread.is_alive()
    assert responses == [409]
    assert not status.get('running')
    assert calls == []


@pytest.mark.parametrize('route', ['update', 'vcp', 'jongga', 'refresh', 'init'])
def test_manual_start_is_rejected_while_scheduled_run_holds_claim(tmp_path, monkeypatch, route):
    import app.routes.common_update_routes as update_routes
    import app.routes.kr_market_data_signals_routes as vcp_routes
    import app.routes.kr_market_jongga_execution_routes as jongga_routes
    import app.routes.kr_market_system_http_routes as system_routes

    for module in (update_routes, vcp_routes, jongga_routes, system_routes):
        monkeypatch.setattr(module, 'get_scheduler_runtime_status', lambda **_kwargs: {'is_data_scheduling_running': True})
    monkeypatch.setattr(system_routes, '_update_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(system_routes, '_resolve_common_update_handlers', lambda: (None, None, None))
    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    calls = []
    app = Flask(__name__)
    blueprint = Blueprint('test_manual_start', __name__)
    logger = logging.getLogger(__name__)
    if route == 'update':
        ctx = CommonRouteContext(
            logger=logger, update_lock=threading.Lock(), update_status_file=str(tmp_path / 'update_status.json'),
            load_update_status=lambda **_kwargs: {'isRunning': False}, start_update=lambda *_args: calls.append('start'),
            update_item_status=lambda *_args: None, stop_update=lambda: None, finish_update=lambda: None,
            run_background_update=lambda *_args: None, paper_trading=None,
        )
        register_common_update_routes(blueprint, ctx)
        path = '/system/start-update'
    elif route == 'vcp':
        _register_vcp_run_route(blueprint, logger=logger, vcp_status={}, data_dir_getter=lambda: str(tmp_path),
                                start_vcp_screener_run=lambda **_kwargs: (200, calls.append('start')),
                                run_vcp_background=lambda *_args: None)
        path = '/signals/run'
    elif route == 'jongga':
        _register_jongga_run_status_routes(
            blueprint, data_dir=str(tmp_path), logger=logger, load_json_file=lambda *_args, **_kwargs: {},
            launch_jongga_v2_screener=lambda **_kwargs: (200, calls.append('start')),
            load_v2_status=lambda: {}, save_v2_status=lambda _value: True, run_jongga_background=lambda *_args: None,
        )
        path = '/jongga-v2/run'
    else:
        deps = {
            'launch_background_update_job': lambda **_kwargs: (200, calls.append('start')),
            'launch_init_data_update': lambda **_kwargs: (200, calls.append('start')),
        }
        if route == 'refresh':
            system_routes._register_refresh_route(blueprint, logger=logger, deps=deps)
            path = '/refresh'
        else:
            system_routes._register_init_data_route(blueprint, logger=logger, deps=deps)
            path = '/init-data'
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    response = app.test_client().post(path, json={})
    assert response.status_code == 409
    assert calls == []


def test_vcp_claim_is_recorded_while_shared_entry_lock_is_held(tmp_path, monkeypatch):
    import app.routes.kr_market_data_signals_routes as routes

    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    monkeypatch.setattr(routes, 'get_scheduler_runtime_status', lambda **_kwargs: {})
    observed = []

    def start(**_kwargs):
        with open(tmp_path / 'closing_entry.lock', 'a', encoding='utf-8') as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                observed.append(True)
            else:
                observed.append(False)
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        return 200, {'status': 'started'}

    app = Flask(__name__)
    blueprint = Blueprint('test_vcp_lock', __name__)
    routes._register_vcp_run_route(
        blueprint, logger=logging.getLogger(__name__), vcp_status={}, data_dir_getter=lambda: str(tmp_path),
        start_vcp_screener_run=start, run_vcp_background=lambda *_args: None,
    )
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    assert app.test_client().post('/signals/run', json={}).status_code == 200
    assert observed == [True]


def test_manual_vcp_waits_for_scheduler_claim_before_starting(tmp_path, monkeypatch):
    import json
    import app.routes.kr_market_data_signals_routes as routes
    from services.scheduler_runtime_status_service import closing_entry_lock

    monkeypatch.setenv('ADMIN_EMAILS', 'admin@example.com')
    calls = []
    app = Flask(__name__)
    blueprint = Blueprint('test_vcp_race', __name__)
    routes._register_vcp_run_route(
        blueprint, logger=logging.getLogger(__name__), vcp_status={}, data_dir_getter=lambda: str(tmp_path),
        start_vcp_screener_run=lambda **_kwargs: (200, calls.append('start')),
        run_vcp_background=lambda *_args: None,
    )
    app.register_blueprint(blueprint)

    @app.before_request
    def _admin():
        g.user_email = 'admin@example.com'

    attempting = threading.Event()
    responses = []

    def request_start():
        attempting.set()
        responses.append(app.test_client().post('/signals/run', json={}).status_code)

    with closing_entry_lock(str(tmp_path)):
        thread = threading.Thread(target=request_start)
        thread.start()
        assert attempting.wait(2)
        (tmp_path / 'scheduler_runtime_status.json').write_text(
            json.dumps({'is_data_scheduling_running': True}), encoding='utf-8'
        )
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert responses == [409]
    assert calls == []
