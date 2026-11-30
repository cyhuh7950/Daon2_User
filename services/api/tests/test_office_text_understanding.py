"""PPTX·DOCX 글자층 이해(WO-N11 ⓪ 작업 5).

PDF 글자층처럼 서버가 슬라이드·부분마다 글자 전부를 저장하고, 모델은 앞부분으로 제목·요약만 만든다.
"""
from __future__ import annotations

import json
import time
import tracemalloc
import unittest
from contextlib import contextmanager

from daon2_user_api.document_processing import (
    DocumentProcessingContext, DocumentProcessingService, StoredSourceDocument,
)
from daon2_user_api.document_understanding_adapter import DocumentUnderstandingError
from daon2_user_api.docx_source import docx_parts, read_docx
from daon2_user_api.office_text_understanding import (
    OfficeTextDocumentAdapter, decode_office_locator, encode_office_locator, office_page_texts, office_page_view,
)
from daon2_user_api.pptx_source import read_pptx
from daon2_user_api.workspace_model_defaults import ResolvedModel
from legacy_office_results import DOCX_MIME, PPTX_MIME
from test_docx_source import docx_bytes, paragraph as docx_paragraph, table as docx_table
from test_pptx_source import notes, paragraph, pptx_parts, shape, slide, table, with_notes, zip_bytes
from test_document_processing import Adapter, AdapterFactory, RecordingRepository

CONTEXT = DocumentProcessingContext('tenant-cp3', 'workspace-cp3', 'actor-cp3', 'trace-cp3', 'policy-v1')
FIRST = 'The project budget is 500 million won in total.'
SECOND = 'Proposals must be submitted by the deadline in writing.'


def deck(*slides_xml, notes_xml=None):
    parts = pptx_parts(list(slides_xml))
    if notes_xml is not None: with_notes(parts, notes_xml, 3)
    return zip_bytes(parts)


def sample_deck():
    # 2장은 글자가 없다(빈 도형). 3장은 표와 노트.
    return deck(slide(shape(2, [paragraph(FIRST), paragraph('')])), slide(shape(2, [paragraph('')])),
                slide(table(3, (('amount', '57000'), ('currency', 'KRW')))), notes_xml=notes(shape(4, [paragraph(SECOND)])))


def sample_docx():
    long = ' '.join(['Requirement text.'] * 200)  # 약 3,600자 → 3,000자 근처에서 부분이 나뉜다.
    return docx_bytes(docx_paragraph(FIRST) + docx_paragraph('') + docx_paragraph(long)
                      + docx_table([[docx_paragraph('57000'), docx_paragraph('KRW')]]) + docx_paragraph(SECOND))


def stored(content, kind='pptx'):
    return StoredSourceDocument('source-cp3', 'source-version-cp3', f'plan.{kind}', content,
                                PPTX_MIME if kind == 'pptx' else DOCX_MIME)


def model(kind='external_api', provider='UPSTAGE', capability='text_generation'):
    return ResolvedModel('selected-connection', provider, 'synthetic-model', capability,
        'https://api.example.test/v1', 1, 1, 1, kind, 'provider', True, bytearray(b'synthetic-key'))


def reply(title='Plan', summary='A summary without figures.', facts=(FIRST,)):
    return json.dumps({'title': title, 'summary': summary, 'key_facts': list(facts)})


class Transport:
    def __init__(self, *contents):
        self.contents, self.calls = list(contents), []

    def post_json(self, *, url, api_key, payload, timeout_seconds):
        self.calls.append((url, payload))
        return {'model': 'synthetic-model', 'choices': [{'message': {'content': self.contents.pop(0)}}]}

    def post_json_no_auth(self, *, url, payload, timeout_seconds):
        self.calls.append((url, payload))
        return {'model': 'synthetic-model', 'message': {'content': self.contents.pop(0)}}


def understand(transport, document, selection=None, authorize=lambda size: None):
    return OfficeTextDocumentAdapter(transport).understand(document, selection or model(), CONTEXT, authorize_egress=authorize)


class OfficeTextUnderstandingTests(unittest.TestCase):
    def test_office_text_layer_stores_full_text(self):
        pptx = understand(Transport(reply()), stored(sample_deck()))
        self.assertEqual(pptx.status, 'ready')
        self.assertIsNone(pptx.conflict)
        self.assertEqual(pptx.parser.page_texts, ((1, FIRST), (3, f'amount\n57000\ncurrency\nKRW\n{SECOND}')))
        self.assertEqual(pptx.parser.pages, (1, 3))
        self.assertEqual(pptx.parser.role, 'office_text_layer')
        self.assertEqual(pptx.parser.text, pptx.parser.markdown)
        self.assertEqual(pptx.parser.text, '\n\n'.join(text for _, text in pptx.parser.page_texts))
        self.assertEqual((pptx.lineage['source_format'], pptx.lineage['parser_role']), ('pptx_text', 'office_text_layer'))
        self.assertEqual(pptx.semantic.key_facts, (FIRST,))
        self.assertEqual((pptx.parser.slide_evidence, pptx.parser.block_evidence), ((), ()))

        content = sample_docx()
        expected = tuple((number, '\n'.join(b['text'] for b in blocks if b['text'].strip()))
                         for number, blocks in docx_parts(read_docx(content)))
        self.assertGreater(len(expected), 1)
        docx = understand(Transport('broken', 'still broken'), stored(content, 'docx'))
        # 모델 응답이 두 번 다 틀려도 본문은 저장되고 문서는 준비된다.
        self.assertEqual(docx.status, 'ready')
        self.assertEqual(docx.parser.page_texts, expected)
        self.assertEqual(docx.lineage['source_format'], 'docx_text')
        self.assertEqual((docx.semantic.title, docx.lineage['title_source']), ('plan', 'filename'))
        self.assertTrue(all(fact in docx.parser.text for fact in docx.semantic.key_facts))
        self.assertEqual(office_page_texts('docx_part', read_docx(content)), expected)

    def test_sent_bytes_capped_and_egress_authorized(self):
        slides = [slide(shape(2, [paragraph(f'Slide {n} ' + 'lorem ipsum dolor sit amet ' * 40)])) for n in range(1, 61)]
        transport, sizes = Transport(reply(facts=('Slide 1',))), []
        result = understand(transport, stored(deck(*slides)), authorize=sizes.append)
        sent = transport.calls[0][1]['messages'][1]['content']
        self.assertLessEqual(len(sent.encode()), 32 * 1024)
        self.assertEqual(sizes, [len(sent.encode())])
        self.assertEqual(result.lineage['sent_bytes'], str(len(sent.encode())))
        self.assertEqual(len(result.parser.page_texts), 60)
        self.assertGreater(len(result.parser.text.encode()), 32 * 1024)

        phone = deck(slide(shape(2, [paragraph('Contact the office.'), paragraph('Call 010-1234-5678 for details.')])))
        external = Transport(reply(facts=('Contact the office.',)))
        understand(external, stored(phone))
        self.assertNotIn('1234-5678', external.calls[0][1]['messages'][1]['content'])
        internal = Transport(reply(facts=('Contact the office.',)))
        understand(internal, stored(phone), model(kind='server_internal', provider='OLLAMA'))
        self.assertTrue(internal.calls[0][0].endswith('/api/chat'))
        self.assertIn('010-1234-5678', internal.calls[0][1]['messages'][1]['content'])

        denied = Transport(reply())

        def deny(size):
            raise DocumentUnderstandingError('EGRESS_POLICY_DENIED', status=403)
        with self.assertRaisesRegex(DocumentUnderstandingError, 'EGRESS_POLICY_DENIED'):
            understand(denied, stored(sample_deck()), authorize=deny)
        self.assertEqual(denied.calls, [])

    def test_office_without_text_is_rejected(self):
        for document in (stored(deck(slide(shape(2, [paragraph(''), paragraph('   ')])), slide(''))),
                         stored(docx_bytes(docx_paragraph('') + docx_paragraph(' ')), 'docx')):
            with self.subTest(document=document.filename):
                transport = Transport(reply())
                with self.assertRaises(DocumentUnderstandingError) as caught:
                    understand(transport, document)
                self.assertEqual((caught.exception.code, caught.exception.status), ('OFFICE_TEXT_NOT_FOUND', 422))
                self.assertEqual(transport.calls, [])

    def test_wrong_capability_and_unreadable_original_are_refused(self):
        with self.assertRaisesRegex(DocumentUnderstandingError, 'DOCUMENT_PROVIDER_ADAPTER_UNAVAILABLE'):
            understand(Transport(reply()), stored(sample_deck()), model(capability='image_understanding'))
        transport = Transport(reply())
        with self.assertRaisesRegex(DocumentUnderstandingError, 'SOURCE_OBJECT_NOT_READY'):
            understand(transport, stored(b'not a zip'))
        with self.assertRaisesRegex(DocumentUnderstandingError, 'SOURCE_OBJECT_NOT_READY'):
            understand(transport, StoredSourceDocument('s', 'v', 'plan.pdf', sample_deck(), 'application/pdf'))
        self.assertEqual(transport.calls, [])

    def test_office_locator_is_canonical_and_bounded(self):
        self.assertEqual(encode_office_locator('pptx_slide', 3), '{"slide":3}')
        self.assertEqual(encode_office_locator('docx_part', 12), '{"part":12}')
        self.assertEqual(decode_office_locator('pptx_slide', '{"slide":300}'), 300)
        self.assertEqual(decode_office_locator('docx_part', '{"part":20000}'), 20000)
        for kind, value in (('pptx_slide', '{"slide":301}'), ('pptx_slide', '{"slide":0}'), ('pptx_slide', '{"slide": 3}'),
                            ('pptx_slide', '{"slide":true}'), ('pptx_slide', '{"part":3}'), ('pptx_slide', '{"slide":3,"slide":3}'),
                            ('docx_part', '{"part":20001}'), ('docx_part', '{"part":"1"}'), ('docx_part', 3), ('page', '{"slide":1}')):
            with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                decode_office_locator(kind, value)

    def test_page_view_lists_every_block_and_truncates_at_256kib(self):
        document = read_pptx(sample_deck())
        view = office_page_view('pptx_slide', document, 3, 'source-version-cp3')
        self.assertEqual(set(view), {'source_version_id', 'source_sha256', 'serialization_version', 'slide', 'blocks', 'truncated'})
        self.assertEqual(view['slide'], 3)
        self.assertEqual([b['block_id'] for b in view['blocks']],
                         ['s:3:tb:3:r:1:c:1:p:1', 's:3:tb:3:r:1:c:2:p:1', 's:3:tb:3:r:2:c:1:p:1', 's:3:tb:3:r:2:c:2:p:1', 's:3:nt:4:p:1'])
        self.assertFalse(view['truncated'])
        with self.assertRaises(ValueError):
            office_page_view('pptx_slide', document, 2, 'source-version-cp3')  # 글자 없는 장
        big = read_pptx(deck(slide(shape(2, [paragraph(f'{n} ' + '가' * 19000) for n in range(8)]))))
        truncated = office_page_view('pptx_slide', big, 1, 'source-version-cp3')
        self.assertTrue(truncated['truncated'])
        self.assertLess(len(truncated['blocks']), 8)
        from daon2_user_api.data_canon import canonical_json_bytes
        self.assertLessEqual(len(canonical_json_bytes(truncated)), 256 * 1024)
        docx = read_docx(sample_docx())
        part = office_page_view('docx_part', docx, 1, 'source-version-cp3')
        self.assertEqual(part['part'], 1)
        self.assertEqual(part['blocks'][0]['text'], FIRST)


class OfficeProcessingRouteTests(unittest.TestCase):
    def run_service(self, document, selection):
        calls, used, guarded = [], [], []

        class Repository(RecordingRepository):
            def load_source_document(inner, context, source_id, *, processing_run_id=None):
                return document

        class Resolver:
            @contextmanager
            def resolve(inner, context, capability):
                calls.append(capability)
                yield selection

        class Guard:
            def authorize(inner, context, selections, size_bytes=None):
                guarded.append((tuple(m.provider_code for m in selections), size_bytes))

        class Office:
            def understand(inner, document, selection, context, *, authorize_egress):
                used.append((document.filename, selection.provider_code))
                return OfficeTextDocumentAdapter(Transport(reply())).understand(document, selection, context, authorize_egress=authorize_egress)

        repository = Repository()
        service = DocumentProcessingService(repository, Resolver(), AdapterFactory(Adapter()), egress_guard=Guard(),
                                            office_text_adapter=Office())
        result = service.process_existing(CONTEXT, source_id='source-cp3', processing_run_id='run-cp3')
        return result, repository, calls, used, guarded

    def test_processing_routes_office_to_text_layer_with_any_text_model(self):
        for kind, content in (('pptx', sample_deck()), ('docx', sample_docx())):
            for selection in (model(), model(kind='server_internal', provider='OLLAMA')):
                with self.subTest(kind=kind, provider=selection.provider_code):
                    result, repository, calls, used, guarded = self.run_service(stored(content, kind), selection)
                    self.assertEqual(result.lineage['source_format'], f'{kind}_text')
                    self.assertEqual(calls, ['text_generation'])
                    self.assertEqual(used, [(f'plan.{kind}', selection.provider_code)])
                    # 보내는 바이트로 판정한다(PDF 글자층과 같다).
                    self.assertEqual(guarded, [((selection.provider_code,), int(result.lineage['sent_bytes']))])
                    self.assertIn(('complete', ('run-cp3', 'ready')), repository.events)

    def test_processing_failure_is_recorded_with_office_code(self):
        class Repository(RecordingRepository):
            def load_source_document(inner, context, source_id, *, processing_run_id=None):
                return stored(deck(slide(shape(2, [paragraph('')]))))

        class Resolver:
            @contextmanager
            def resolve(inner, context, capability):
                yield model()

        class Guard:
            def authorize(inner, context, selections, size_bytes=None):
                pass

        repository = Repository()
        service = DocumentProcessingService(repository, Resolver(), AdapterFactory(Adapter()), egress_guard=Guard(),
                                            office_text_adapter=OfficeTextDocumentAdapter(Transport()))
        with self.assertRaisesRegex(DocumentUnderstandingError, 'OFFICE_TEXT_NOT_FOUND'):
            service.process_existing(CONTEXT, source_id='source-cp3', processing_run_id='run-cp3')
        self.assertEqual(repository.events[-1], ('fail', ('run-cp3', 'OFFICE_TEXT_NOT_FOUND', False)))


class OfficeQuestionRequestSizeTests(unittest.TestCase):
    def test_question_context_from_ten_office_chunks_stays_under_request_cap(self):
        """색인 조각 10개로 만든 질문 요청이 질문 답변 요청 상한(64KiB) 검사를 통과한다(장 전체를 조각으로 쓰면 넘는다)."""
        from unittest.mock import patch
        from test_document_index_postgres import FakeCloudStore
        from daon2_user_api.document_index_postgres import IndexedEvidenceChunk, PostgresDocumentIndex
        from daon2_user_api.question_answering import GroundedQuestionRequest, OpenAICompatibleTextGenerationAdapter, TextModelSelection
        from daon2_user_api.question_answering_service import _QaMediaBridgeDiagnosticAdapter
        body = '사업 범위와 일정은 계약 조건에 따라 정한다 납품 기한 ' * 40
        content = deck(*[slide(shape(2, [paragraph(f'{n}-{k} {body}') for k in range(6)])) for n in range(1, 11)])
        result = understand(Transport(reply(facts=())), stored(content))
        self.assertTrue(all(len(text) > 6000 for _, text in result.parser.page_texts))
        cloud = FakeCloudStore()
        cloud.connection.understanding_payload = {
            'source_id': result.source_id, 'source_version_id': result.source_version_id, 'status': 'ready',
            'semantic': {'key_facts': list(result.semantic.key_facts)},
            'parser_validation': {'role': 'office_text_layer', 'pages': list(result.parser.pages),
                                  'page_texts': [{'page': p, 'text': t} for p, t in result.parser.page_texts]},
            'lineage': dict(result.lineage)}
        index = PostgresDocumentIndex(cloud)
        index.index_result(CONTEXT, result)
        found = index.search(CONTEXT, source_id=result.source_id, source_version_id=result.source_version_id, query='납품 기한 계약', limit=10)
        self.assertEqual(len(found), 10)
        selection = TextModelSelection('UPSTAGE', 'https://api.upstage.ai/v1', 'profile', 'deployment', 'solar', 1, 'external_api')
        adapter = object.__new__(_QaMediaBridgeDiagnosticAdapter)

        def check(evidence):
            payload = OpenAICompatibleTextGenerationAdapter.provider_payload(GroundedQuestionRequest('납품 기한은?', evidence, 'trace-cp3'), selection)
            with patch.object(OpenAICompatibleTextGenerationAdapter, '_post', side_effect=RuntimeError('sent')):
                adapter._post(selection, payload)  # 상한을 넘으면 ValueError, 넘지 않으면 실제 전송 단계(RuntimeError)
        with self.assertRaisesRegex(RuntimeError, 'sent'):
            check(found)
        whole = tuple(IndexedEvidenceChunk(f'chunk-{p}', result.source_id, result.source_version_id, p, t, f'span-{p}', 1.0,
                                           'pptx_slide', f'{{"slide":{p}}}') for p, t in result.parser.page_texts)
        with self.assertRaisesRegex(ValueError, 'TEXT_GENERATION_FAILED'):
            check(whole)


class LargeOfficeDocumentTests(unittest.TestCase):
    def test_large_office_document_completes(self):
        """300장·약 150만 자 덱을 이해(가짜 모델)·색인까지 한 번에 돌린다. 걸린 시간과 최대 메모리를 잰다."""
        from test_document_index_postgres import FakeCloudStore
        from daon2_user_api.document_index_postgres import PostgresDocumentIndex
        line = '사업 범위와 일정은 계약 조건에 따라 정한다. Scope and schedule follow the contract terms. '
        body = (line * 80)[:1000]
        content = deck(*[slide(shape(2, [paragraph(f'{n}-{k} {body}') for k in range(5)])) for n in range(1, 301)])
        tracemalloc.start()
        started = time.perf_counter()
        result = understand(Transport(reply(facts=())), stored(content))
        cloud = FakeCloudStore()
        cloud.connection.understanding_payload = {
            'source_id': result.source_id, 'source_version_id': result.source_version_id, 'status': 'ready',
            'semantic': {'key_facts': list(result.semantic.key_facts)},
            'parser_validation': {'role': 'office_text_layer', 'pages': list(result.parser.pages),
                                  'page_texts': [{'page': p, 'text': t} for p, t in result.parser.page_texts]},
            'lineage': dict(result.lineage)}
        PostgresDocumentIndex(cloud).index_result(CONTEXT, result)
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        characters = sum(len(text) for _, text in result.parser.page_texts)
        print(f'\n[large-office] slides=300 chars={characters} bytes={len(content)} seconds={elapsed:.2f} peak_mib={peak / 1048576:.1f}')
        self.assertEqual(len(result.parser.page_texts), 300)
        self.assertGreater(characters, 1_400_000)
        chunks = cloud.connection.index_payload['chunks']
        self.assertEqual(len({c['page'] for c in chunks}), 300)
        self.assertTrue(all(len(c['text']) <= 1200 for c in chunks))
        self.assertLess(elapsed, 600)
        self.assertLess(peak, 384 * 1024 * 1024)


if __name__ == '__main__':
    unittest.main()
