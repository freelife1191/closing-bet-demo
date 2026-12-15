#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI가 재서술한 금액/가격 대신 원자료 숫자만 표시한다."""
import pytest
from engine.exceptions import LLMResponseParseError
from engine.llm_analyzer_parsers import validate_jongga_results



def valid_reason():
    body = '원자재 가격과 정부 지원, 원전 수요를 확인하고 기업의 실적과 시장 환경을 함께 검토합니다. 단기 변동성과 추세 지속 여부를 살피며 확인되지 않은 정보로 성급하게 판단하지 않습니다.'
    return ' '.join(f'{marker} {label}: {body}' for marker,label in zip('①②③④⑤',['뉴스/재료 분석','거래대금/거래량 평가','수급 동향','리스크 요인','매매 전략']))

def inputs():
    return [{'stock':{'stock_name':'삼성전자','current_price':275000,'trading_value':9208918133058},'supply':{'foreign_buy_5d':1558400000000,'inst_buy_5d':3437200000000}}]


@pytest.mark.parametrize('reason', ['거래대금 92조 89억 원', '거래대금은구십이조원대', '수익률은오퍼센트대', '평가점수는십점대', '거래대금은삼백달러선', '수급은두배정도', '한조원', '거래대금은구십이조원', '수익률은오퍼센트', '수급은두배', '삼백 달러', '목표 ③만원', '80조 47억', '십억 원', '수십 퍼센트', '비중 %', '손절은 300,000원', '목표 삼십만원', '수익률 ５％', '외인 매수가 두 배'])
def test_unverified_numbers_are_rejected(reason):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+reason}},items=inputs())


def test_qualitative_reason_gets_deterministic_input_facts():
    result=validate_jongga_results(results={'삼성전자':{'reason':valid_reason()}},items=inputs())
    text=result['삼성전자']['reason']
    assert '9조 2,089억원' in text and '9,208,918,133,058원' in text
    assert '현재가: 275,000원' in text
    assert '1,558,400,000,000원' in text
    assert '92조' not in text


@pytest.mark.parametrize('results',[{}, {'다른종목':{'reason':'정성 분석'}}])
def test_missing_or_extra_stock_fails_closed(results):
    with pytest.raises(LLMResponseParseError):validate_jongga_results(results=results,items=inputs())


def test_analyzer_retries_once_then_uses_checked_reason(monkeypatch):
    import asyncio,json
    from engine.llm_analyzer import LLMAnalyzer
    a=LLMAnalyzer.__new__(LLMAnalyzer)
    a.provider='gemini';a._client=object();a._retry_strategy=None
    a._client_init_attempted=True;a._api_key_source='test';a._last_loaded_key='test';a._missing_key_warned=False
    responses=iter(['거래대금 92조89억원',valid_reason()])
    calls=[]
    async def fake_execute(prompt,timeout):
        calls.append(prompt)
        return json.dumps([{'name':'삼성전자','reason':next(responses),'action':'HOLD','score':1,'confidence':70}])
    monkeypatch.setattr(a,'_execute_llm_call',fake_execute)
    result=asyncio.run(a.analyze_news_batch_jongga(inputs()))
    assert len(calls)==2 and '9조 2,089억원' in result['삼성전자']['reason']


def test_repeated_invalid_response_raises_and_phase3_cannot_swallow(monkeypatch):
    import asyncio,json
    from engine.llm_analyzer import LLMAnalyzer
    from engine.phases_news_llm import Phase3LLMAnalyzer
    a=LLMAnalyzer.__new__(LLMAnalyzer)
    a.provider='gemini';a._client=object();a._retry_strategy=None
    a._client_init_attempted=True;a._api_key_source='test';a._last_loaded_key='test';a._missing_key_warned=False
    calls=[]
    async def bad(prompt,timeout):
        calls.append(prompt)
        return json.dumps([{'name':'삼성전자','reason':'손절 300000원'}])
    monkeypatch.setattr(a,'_execute_llm_call',bad)
    with pytest.raises(LLMResponseParseError):asyncio.run(a.analyze_news_batch_jongga(inputs()))
    assert len(calls)==2
    async def fail(*a,**k):raise LLMResponseParseError('', 'unsafe numbers')
    monkeypatch.setattr(a,'analyze_news_batch_jongga',fail)
    with pytest.raises(LLMResponseParseError):asyncio.run(Phase3LLMAnalyzer(a,request_delay=0).execute(inputs()))


@pytest.mark.parametrize('reason',['짧은 분석', '① 뉴스: 호재 ② 거래: 거래 ③ 수급: 매수 ④ 위험: 과열 ⑤ 전략: 관망'])
def test_incomplete_sections_are_rejected(reason):
    with pytest.raises(LLMResponseParseError):validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs())


def test_missing_client_stops_actual_screener_before_save(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock
    from engine import generator as module
    from engine.phases_news_llm import Phase3LLMAnalyzer
    class FakeGenerator:
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def generate(self,**kwargs):
            return await Phase3LLMAnalyzer(SimpleNamespace(client=None),request_delay=0).execute(inputs())
    monkeypatch.setattr(module,'SignalGenerator',lambda **kw:FakeGenerator())
    save=Mock(side_effect=AssertionError('must not save'))
    monkeypatch.setattr(module,'save_result_to_json',save)
    with pytest.raises(LLMResponseParseError):asyncio.run(module.run_screener(target_date='2026-09-21'))
    save.assert_not_called()


# [JONGGA-045] 2026-12-07·12-15 정기 실행이 수치 없는 평범한 문장 때문에 중단됐다
@pytest.mark.parametrize('phrase', ['이 점을 고려하면 신중해야 합니다', '이 배경에는 정책 기대가 있습니다', '매수세 점차 강화',
                                    '추세 점검이 필요합니다', '수급 개선의 이점이 있습니다', '공급망 일원화 흐름', '업계의 일원으로서 입지'])
def test_plain_korean_prose_is_not_a_number(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


def test_section_marker_before_any_header_is_not_a_number():
    reason=valid_reason().replace('③ 수급 동향','③ 외국인/기관 수급').replace('④ 리스크 요인','④ 주요 위험')
    validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs())


def test_codex_rewrites_once_with_the_failure_reason(monkeypatch):
    import asyncio,json
    from engine.llm_analyzer import LLMAnalyzer
    a=LLMAnalyzer.__new__(LLMAnalyzer)
    a.provider='codex';a._client=object();a._retry_strategy=None
    a._client_init_attempted=True;a._api_key_source='test';a._last_loaded_key='test';a._missing_key_warned=False
    responses=iter([valid_reason()+' 4분기 실적',valid_reason()])
    calls=[]
    async def fake_execute(prompt,timeout):
        calls.append(prompt)
        return json.dumps([{'name':'삼성전자','reason':next(responses),'action':'HOLD','score':1,'confidence':70}])
    monkeypatch.setattr(a,'_execute_llm_call',fake_execute)
    result=asyncio.run(a.analyze_news_batch_jongga(inputs()))
    assert len(calls)==2 and "'4'" in calls[1] and '[원자료 수치]' in result['삼성전자']['reason']


def test_claude_still_gets_a_single_attempt(monkeypatch):
    import asyncio,json
    from engine.llm_analyzer import LLMAnalyzer
    a=LLMAnalyzer.__new__(LLMAnalyzer)
    a.provider='claude';a._client=object();a._retry_strategy=None
    a._client_init_attempted=True;a._api_key_source='test';a._last_loaded_key='test';a._missing_key_warned=False
    calls=[]
    async def bad(prompt,timeout):
        calls.append(prompt)
        return json.dumps([{'name':'삼성전자','reason':'손절 300000원'}])
    monkeypatch.setattr(a,'_execute_llm_call',bad)
    with pytest.raises(LLMResponseParseError):asyncio.run(a.analyze_news_batch_jongga(inputs()))
    assert len(calls)==1


# [JONGGA-046] 「이」「일」은 지시어·명사로 쓰이는 조합(이 점, 이점, 붙여 쓴 일원)만 예외다. 나머지 단위와는 수량이다
@pytest.mark.parametrize('phrase', ['수익률은 이 퍼센트 수준', '손절은 일 원 아래', '일 달러 선', '외인 매수가 이 배',
                                    '이 원 차이', '일 점 차이', '이점 오 점'])
def test_standalone_i_and_il_with_other_units_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-047] 단어 안의 한 글자(연구원·시사점)와 정해 둔 단어는 수량이 아니다. 확실한 숫자 뒤 단어는 수량이다
@pytest.mark.parametrize('phrase', ['주요 시사점을 살펴봅니다', '증권사 연구원 의견', '평범한 회사원', '분석의 제한점',
                                    '증가세 점차 확대', '삼원계 배터리 수요', '영원한 호재는 없습니다', '신입 사원 채용',
                                    '구원투수 역할', '수원 공장 증설'])
def test_words_containing_numeral_syllables_pass(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['두 배당', '삼십 원가', '두 배경', '거래대금두배', '네 점차'])
def test_clear_numerals_before_word_like_units_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-049] 독립 검토: 앞 단어에 붙여 쓴 수치, 콜론 뒤 마커, 남은 오판
@pytest.mark.parametrize('phrase', ['거래대금세배 증가', '거래대금열배 증가', '전일보다삼배 늘었습니다', '약오배 수준', '약십배 수준',
                                    '최대백배', '주당천원 배당', '약만원 하락', '약칠퍼센트 상승', '목표치오퍼센트', '점수는 오점',
                                    '점수는오점', '외국인 매수 ③배:'])
def test_glued_figures_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


def test_marker_followed_by_colon_and_next_marker_is_a_number():
    reason=valid_reason().replace('③ 수급 동향','거래량 ②배:③ 수급 동향')
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs())


@pytest.mark.parametrize('phrase', ['이 배터리 수요', '이 배임 혐의', '이 원유 가격', '이 원청 계약',
                                    '이 엔비디아 효과', '이 엔화 약세', '이 달러화 강세', '이 위안화 약세'])
def test_more_plain_prose_passes(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


def test_stock_name_under_evaluation_is_not_a_number():
    items=[{'stock':{'stock_name':'삼원강재','current_price':5000,'trading_value':1_000_000_000},'supply':{}}]
    validate_jongga_results(results={'삼원강재':{'reason':valid_reason()+' 삼원강재의 수주'}},items=items)


def test_error_names_the_stock():
    with pytest.raises(LLMResponseParseError, match='삼성전자'):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' 두 배'}},items=inputs())


# [JONGGA-049] 재검토: 「배정도」「배상승」, 종목명 제거 경계, 띄어 쓴 통화명
@pytest.mark.parametrize('phrase', ['거래량이 세 배정도 늘었습니다', '거래대금이 이 배정도 증가', '주가가 세 배상승했습니다'])
def test_multiple_glued_to_following_word_is_a_number(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['거래대금 이 원삼성전자화', '거래대금세원 증가'])
def test_name_removal_does_not_hide_figures(phrase):
    items=[{'stock':{'stock_name':name,'current_price':5000,'trading_value':1_000_000_000},'supply':{}}
           for name in (['세원'] if '세원' in phrase else ['삼성전자'])]
    name=items[0]['stock']['stock_name']
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={name:{'reason':valid_reason()+' '+phrase}},items=items)


@pytest.mark.parametrize('phrase', ['이 달러 강세는 수출주에 유리합니다', '이 위안 약세', '이 엔 약세'])
def test_demonstrative_before_currency_passes(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['약오원 하락', '목표치오원', '평균칠점 수준'])
def test_glued_single_numerals_outside_word_syllables_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['약이원 하락', '약일점 차이', '평균구점 수준', '총점사점', '약구원 차이', '목표치일원'])
def test_glued_numerals_outside_listed_words_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-050] 남은 한계: 지시어는 뒤에 오는 말로, 점수 문맥은 앞의 말로 가린다
@pytest.mark.parametrize('phrase', ['이 점 상향', '평가 점수는 이점', '점수가 이 점에 그쳤습니다', '이 달러 수준', '이 위안 차이',
                                    '총점은 오점이다', '세 배상향', '두 배정'])
def test_remaining_limits_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['이 점에서 긍정적입니다', '이 점이 중요합니다', '이 점도 고려합니다', '이 배정 물량', '이 배상 책임',
                                    '실적의 오점', '오점을 남겼습니다', '이점이 있습니다', '경쟁 우위의 이점.'])
def test_remaining_limits_prose_passes(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-050] 4차 검토: 붙은 숫자는 앞말이 수량을 알릴 때만 수량, 흔한 -점 단어 통과
@pytest.mark.parametrize('phrase', ['공통점과 차이점을 살펴봅니다', '경쟁사와의 유사점', '특이점은 없습니다', '감사원 감사 결과가 변수입니다',
                                    '원가 이점 확대가 기대됩니다', '규모의 경제 이점 부각', '이 점 참고하시기 바랍니다',
                                    '이 점 유념해야 합니다', '신용점수 개선의 이점이 있습니다', '이 원달러 환율', '이 엔저 흐름',
                                    '실적에 오점 없이'])
def test_fourth_review_prose_passes(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['일 점차이 접전', '삼 원가량 하락', '평점은 이점', '이 점 차이', '이 점 수준'])
def test_fourth_review_figures_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-051] 5차 검토 마무리
@pytest.mark.parametrize('phrase', ['평가 결과 이 점 올랐습니다', '평가에서 이 점 받았습니다', '평가구점 수준', '투자매력도사점',
                                    '전일대비일원 하락', '주가이원 차이', '기준가이원'])
def test_fifth_review_figures_are_numbers(phrase):
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


@pytest.mark.parametrize('phrase', ['총점 관리 측면의 시사점', '점수보다 중요한 차이점은 수급입니다', '이 점 받아들여야 합니다'])
def test_fifth_review_prose_passes(phrase):
    validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' '+phrase}},items=inputs())


# [JONGGA-052] 마지막 시도에서는 수치가 든 문장만 빼고 저장한다
def test_redact_removes_only_sentences_with_numbers():
    reason=valid_reason()+' 외인 매수가 두 배 늘었습니다. 수급 흐름은 이어집니다.'
    result=validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs(),redact=True)
    text=result['삼성전자']['reason']
    assert '두 배' not in text and '수급 흐름은 이어집니다.' in text and '[원자료 수치]' in text
    assert all(marker in text for marker in '①②③④⑤')


def test_redact_fails_when_a_section_becomes_too_short():
    reason=valid_reason().replace('③ 수급 동향: 원자재','③ 수급 동향: 외인 매수가 두 배 늘었고 원자재').replace('검토합니다. 단기','검토합니다 단기')
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs(),redact=True)


def test_redact_fails_when_a_header_has_a_number():
    reason=valid_reason().replace('③ 수급 동향','③ 수급 두 배')
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs(),redact=True)


def test_without_redact_a_number_still_fails():
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':valid_reason()+' 두 배 늘었습니다.'}},items=inputs())


@pytest.mark.parametrize('provider,calls_expected', [('codex', 2), ('claude', 1)])
def test_analyzer_redacts_on_the_last_attempt(monkeypatch, provider, calls_expected):
    import asyncio,json
    from engine.llm_analyzer import LLMAnalyzer
    a=LLMAnalyzer.__new__(LLMAnalyzer)
    a.provider=provider;a._client=object();a._retry_strategy=None
    a._client_init_attempted=True;a._api_key_source='test';a._last_loaded_key='test';a._missing_key_warned=False
    calls=[]
    async def fake_execute(prompt,timeout):
        calls.append(prompt)
        return json.dumps([{'name':'삼성전자','reason':valid_reason()+' 외인 매수가 두 배 늘었습니다.','action':'HOLD','score':1,'confidence':70}])
    monkeypatch.setattr(a,'_execute_llm_call',fake_execute)
    result=asyncio.run(a.analyze_news_batch_jongga(inputs()))
    assert len(calls)==calls_expected and '두 배' not in result['삼성전자']['reason']


# [JONGGA-052] 검토: 섹션 사이에 남는 글, 머리말, 줄바꿈, 제목의 종목명
def test_redact_fails_when_text_falls_between_sections():
    reason=valid_reason().replace('③ 수급 동향','거래량이 ③배로 늘어난 흐름은 이어집니다. ③ 수급 동향')
    with pytest.raises(LLMResponseParseError):
        validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs(),redact=True)


def test_redact_drops_preamble_and_keeps_line_breaks():
    reason='종합 평가 두 배 상승 기대.\n'+valid_reason().replace(' ②','\n②')+' 외인 매수가 두 배 늘었습니다.'
    text=validate_jongga_results(results={'삼성전자':{'reason':reason}},items=inputs(),redact=True)['삼성전자']['reason']
    assert '두 배' not in text and text.startswith('① 뉴스/재료 분석:') and '\n② ' in text


def test_redact_ignores_the_stock_name_in_a_header():
    items=[{'stock':{'stock_name':'세원정공','current_price':5000,'trading_value':1_000_000_000},'supply':{}}]
    reason=valid_reason().replace('① 뉴스/재료 분석','① 세원정공 뉴스')+' 외인 매수가 두 배 늘었습니다.'
    text=validate_jongga_results(results={'세원정공':{'reason':reason}},items=items,redact=True)['세원정공']['reason']
    assert '세원정공 뉴스' in text and '두 배' not in text
