"use client";

import { AnswerComparisonPane } from "@daon2-user/ui/answer-comparison";

import { createAnswerComparisonApi } from "../../../lib/answer-comparison-api.js";

const api = createAnswerComparisonApi();

export default function AnswerComparisonPage() {
  return <main className="knowledge-connectors-page comparison-page">
    <nav className="organization-settings-navigation"><a href="/notebooks">Notebook으로</a> · <a href="/settings/model-connections">모델 연결</a> · <a href="/settings/knowledge-connectors">지식 연결</a> · <a href="/settings/tts-engines">TTS 엔진</a></nav>
    <AnswerComparisonPane api={api} />
  </main>;
}
