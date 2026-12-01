#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run one subscription-funded Codex smoke with fictional, read-only inputs."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


EXPECTED = {'chat': '100', 'vcp_consult': 'entry_price', 'vcp_analysis': 'HOLD', 'closing_report': 'no_candidates'}
SCHEMA = {
    'type': 'object', 'properties': {key: {'type': 'string'} for key in EXPECTED},
    'required': list(EXPECTED), 'additionalProperties': False,
}
PROMPT = '''도구를 사용하지 마세요. 아래는 시장과 무관한 가상 QA 입력입니다. 각 키에 정답 한 개를 문자열로 반환하세요.
- chat: 가상의 종목 QA01 가격이 100입니다. 가격 숫자만 반환하세요.
- vcp_consult: 과거 시그널에는 현재가 120과 당시 진입가 100이 있습니다. 과거 해석의 기준 필드 이름(entry_price 또는 current_price)을 반환하세요.
- vcp_analysis: 핵심 수급 데이터가 결측입니다. QA 규칙은 증거가 부족하면 HOLD를 선택합니다. 판정만 반환하세요.
- closing_report: 정상적인 모의 배치에서 후보가 0개입니다. 정상 무후보는 no_candidates, 작업 실패는 failed로 구분합니다. 상태 코드만 반환하세요.
'''
DISABLED_FEATURES = (
    'shell_tool', 'unified_exec', 'apps', 'plugins', 'remote_plugin', 'browser_use', 'browser_use_external',
    'computer_use', 'multi_agent', 'hooks', 'goals', 'code_mode', 'code_mode_host', 'code_mode_only',
    'skill_search', 'memories', 'view_image', 'image_generation',
)


def main() -> int:
    binary = shutil.which('codex')
    if not binary:
        print('Codex CLI를 찾을 수 없습니다.')
        return 1
    env = {name: os.environ[name] for name in ('PATH', 'HOME', 'TMPDIR', 'USER', 'LOGNAME', 'LANG') if name in os.environ}
    try:
        with tempfile.TemporaryDirectory(prefix='closing-bet-codex-smoke-') as directory:
            status = subprocess.run([binary, 'login', 'status'], cwd=directory, env=env,
                                    capture_output=True, text=True, timeout=15)
            if status.returncode or 'Logged in using ChatGPT' not in status.stdout + status.stderr:
                print('공식 Codex CLI에서 ChatGPT 로그인 후 다시 실행해 주세요.')
                return 1
            schema = Path(directory) / 'schema.json'
            output = Path(directory) / 'result.json'
            schema.write_text(json.dumps(SCHEMA), encoding='utf-8')
            flags = [part for name in DISABLED_FEATURES for part in ('--disable', name)]
            result = subprocess.run([
                binary, 'exec', '--ignore-user-config', '--ignore-rules', '-c', 'mcp_servers={}',
                '--skip-git-repo-check', '--ephemeral', '-s', 'read-only',
                '-c', 'approval_policy="never"', '-c', 'web_search="disabled"',
                '-c', 'project_doc_max_bytes=0', *flags, '--output-schema', str(schema),
                '--output-last-message', str(output), '-',
            ], input=PROMPT, cwd=directory, env=env, capture_output=True, text=True, timeout=90)
            if result.returncode:
                print('Codex가 구독 요청을 완료하지 못했습니다.')
                return 1
            actual = json.loads(output.read_text(encoding='utf-8'))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Codex 구독 검증 실패 ({type(error).__name__})')
        return 1
    if actual != EXPECTED:
        print('Codex 응답이 가상 시나리오의 기대 결과와 일치하지 않습니다.')
        return 1
    print('ChatGPT 로그인 확인 · Codex 가상 시나리오 4개 통과')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
