"""예전(WO-N11 ⓪ 전) PPTX·DOCX 이해 결과와 그 원본 표본.

예전 Ollama 블록 이해 모듈은 없앴지만, 이미 저장된 `pptx_block`·`docx_block` 결과와 근거는 그대로 열려야 한다.
이 모듈은 예전 모듈이 내던 결과와 같은 모양을 손으로 만들어 저장·색인·근거 보기 시험에 쓴다.
"""
from __future__ import annotations

import hashlib
import json

from daon2_user_api.document_understanding_adapter import (
    DocumentUnderstandingResult, ParserValidation, SemanticUnderstanding,
)
from daon2_user_api.docx_source import encode_docx_block, read_docx
from daon2_user_api.pptx_source import encode_pptx_block, read_pptx
from test_docx_source import docx_bytes, paragraph as docx_paragraph, table as docx_table
from test_pptx_source import zip_bytes, pptx_parts, slide, shape, paragraph as pptx_paragraph, table as pptx_table

PPTX_MIME = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
_SUBSTATES = ('vision_llm_understanding', 'parser_ocr_validation', 'evidence_reconciliation')


def pptx_original() -> bytes:
    return zip_bytes(pptx_parts([slide(shape(2, [pptx_paragraph(''), pptx_paragraph('Code: REF-DELTA-17 가😀나'),
                                                 pptx_paragraph('Date: 2026-12-08')])), slide(pptx_table(3))]))


def docx_original() -> bytes:
    return docx_bytes(docx_paragraph('') + docx_paragraph('Code: REF-DELTA-17 가😀나') + docx_paragraph('Date: 2026-12-08')
                      + docx_table([[docx_paragraph('57000'), docx_paragraph('KRW')]]))


class Transport:
    """Ollama 질문 답변 시험용 대역(/api/tags·/api/show·/api/chat)."""

    def __init__(self):
        self.events, self.requests = [], []
        self.value = {'title': 'Plan', 'summary': 'REF-DELTA-17', 'key_facts': []}
        self.show = {'capabilities': ['completion', 'thinking'], 'model_info': {'architecture': 'fixture', 'tokenizer.ggml.add_eos_token': True}}
        self.digest = 'a' * 64
        self.error = None

    def get_json_no_auth(self, **kwargs):
        self.events.append('tags'); self.requests.append(kwargs)
        return {'models': [{'name': 'fixture-model', 'digest': self.digest}]}

    def post_json_no_auth(self, **kwargs):
        self.requests.append(kwargs)
        if kwargs['url'].endswith('/api/show'):
            self.events.append('show'); return self.show
        self.events.append('native')
        if self.error: raise self.error
        return {'model': 'fixture-model', 'message': {'content': self.value if isinstance(self.value, str) else json.dumps(self.value, ensure_ascii=False)}}


def _lineage(source_format, document, validator_key, serialization, validator, coverage, prompt):
    return {'source_format': source_format, 'source_digest': document.source_sha256,
            'native_input_digest': hashlib.sha256(document.native_json.encode()).hexdigest(),
            'serialization_version': serialization, validator_key: validator,
            'block_coverage': json.dumps(coverage, ensure_ascii=False, separators=(',', ':')),
            'semantic_model_digest': 'a' * 64, 'semantic_model_id': 'fixture-model',
            'semantic_connection_id': 'local', 'binding_version': '1', 'provider_code': 'OLLAMA',
            'parser_role': 'validation_only', 'prompt_version': prompt,
            'policy_version': 'policy-v1', 'trace_id': 'trace-cp3', 'reconciliation': 'matched'}


def ready_pptx_result() -> DocumentUnderstandingResult:
    """예전 `pptx` 결과(근거 = 블록 안 글자 구간 `pptx_block`)."""
    facts = (('REF-DELTA-17', 's:1:sp:2:p:2', 6, 18), ('2026-12-08', 's:1:sp:2:p:3', 6, 16),
             ('57000', 's:2:tb:3:r:1:c:2:p:1', 0, 5), ('KRW', 's:2:tb:3:r:2:c:2:p:1', 0, 3))
    evidence = tuple({'text': text, 'block_id': block, 'locator_value': encode_pptx_block(block, start, end)}
                     for text, block, start, end in facts)
    document = read_pptx(pptx_original())
    coverage = ['s:1:sp:2:p:2', 's:1:sp:2:p:3', 's:2:tb:3:r:1:c:1:p:1', 's:2:tb:3:r:1:c:2:p:1', 's:2:tb:3:r:2:c:1:p:1', 's:2:tb:3:r:2:c:2:p:1']
    return DocumentUnderstandingResult('source-cp3', 'source-version-cp3', 'ready', _SUBSTATES,
        SemanticUnderstanding('Plan', 'REF-DELTA-17 2026-12-08 57000 KRW', tuple(f[0] for f in facts)),
        ParserValidation('', '', '', (), slide_evidence=evidence),
        _lineage('pptx', document, 'slide_validator_version', 'pptx-structure-v1',
                 'pptx-block-validation-v1', coverage, 'pptx-understanding-v1'))


def ready_docx_result() -> DocumentUnderstandingResult:
    """예전 `docx` 결과(근거 = 블록 안 글자 구간 `docx_block`)."""
    facts = (('REF-DELTA-17', 'p:2', 6, 18), ('2026-12-08', 'p:3', 6, 16),
             ('57000', 't:4:r:1:c:1:p:1', 0, 5), ('KRW', 't:4:r:1:c:2:p:1', 0, 3))
    evidence = tuple({'text': text, 'block_id': block, 'locator_value': encode_docx_block(block, start, end)}
                     for text, block, start, end in facts)
    document = read_docx(docx_original())
    coverage = ['p:2', 'p:3', 't:4:r:1:c:1:p:1', 't:4:r:1:c:2:p:1']
    return DocumentUnderstandingResult('source-cp3', 'source-version-cp3', 'ready', _SUBSTATES,
        SemanticUnderstanding('Plan', 'REF-DELTA-17 2026-12-08 57000 KRW', tuple(f[0] for f in facts)),
        ParserValidation('', '', '', (), block_evidence=evidence),
        _lineage('docx', document, 'block_validator_version', 'docx-structure-v1',
                 'docx-block-validation-v1', coverage, 'docx-understanding-v1'))
