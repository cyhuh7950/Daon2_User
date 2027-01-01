"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { DialogSection } from "./dialog-section.jsx";
import { InfoTip } from "./info-tip.jsx";

// 설정 「답변 비교」(WO-N18). api는 apps/web/lib/answer-comparison-api.js와 같은 모양을 주입한다.
// 어느 답이 어느 갈래인지는 서버가 그 사례의 모든 회차를 판정한 뒤에만 보낸다. 화면은 받은 것만 보인다.

const ARMS = [["documents", "문서만"], ["ontology", "온톨로지 포함"]];
const ITEMS = [["content", "내용"], ["basis", "근거"], ["condition", "조건"]];
const SCORES = [["right", "맞음"], ["partial", "일부 맞음"], ["absent", "없음"], ["wrong", "틀림"]];
const SIDES = ["가", "나"];
const OUTCOME = { answered: "답함", asked: "되물음", no_basis: "근거 없음", failed: "실패" };
const STATUS = { improved: "나아짐", worse: "나빠짐", both_right: "같음(둘 다 만점)", same_short: "같음(만점 아님)", ungraded: "판정 안 됨", not_comparable: "비교 불가", unmeasured: "측정 불가" };
const STATE = { queued: "차례 기다림", running: "도는 중", stopping: "멈추는 중", stopped: "멈춤", failed: "실패", done: "끝남" };
const ACTIVE = new Set(["queued", "running", "stopping"]);
const REASON = {
  ADMIN_LOST: "시작한 사람이 관리자가 아니게 됨", MODEL_UNAVAILABLE: "모델을 쓸 수 없음", MODEL_CHANGED: "도는 동안 모델이 바뀜", EGRESS_NOT_ALLOWED: "전송 정책이 모델을 막음",
  PACKAGE_UNAVAILABLE: "업무 패키지를 읽지 못함", ONTOLOGY_UNAVAILABLE: "온톨로지 연결을 쓸 수 없음", CALL_LIMIT: "모델 호출 상한에 닿음", REPEATED_FAILURE: "실패가 이어져 멈춤",
  NO_PROGRESS: "작업자가 여러 번 중단됨", RUN_ERROR: "실행 오류",
};
const FIELD = { id: "번호", group: "유형", question: "질문", answer: "정답", condition: "조건", sources: "근거", cases: "사례 수", case: "모양" };
const ERROR_TEXT = {
  COMPARISON_NOT_FOUND: "찾을 수 없습니다. 이미 지워졌을 수 있습니다.", COMPARISON_NAME_INVALID: "이름을 1~80자로 입력해 주세요.",
  COMPARISON_VERSION_CONFLICT: "다른 곳에서 먼저 고쳤습니다. 닫고 다시 열어 주세요.", COMPARISON_BUSY: "다른 비교가 돌고 있습니다. 끝난 뒤에 시작할 수 있습니다.",
  COMPARISON_MODEL_UNAVAILABLE: "이 작업공간에서 쓸 수 있는 모델이 없습니다.", COMPARISON_PACKAGE_UNAVAILABLE: "업무 패키지를 읽지 못했습니다.",
  COMPARISON_ONTOLOGY_UNAVAILABLE: "온톨로지 지식 연결을 쓸 수 없습니다.", COMPARISON_LIMIT_INVALID: "모델 호출 상한을 확인해 주세요.",
  COMPARISON_STATE_INVALID: "지금 상태에서는 할 수 없습니다.", COMPARISON_TOO_MANY_RUNS: "실행이 50개입니다. 지난 실행을 지워 주세요.", COMPARISON_MARKS_INVALID: "여섯 칸을 모두 골라 주세요.",
  COMPARISON_NOTHING_TO_RETRY: "다시 돌릴 사례가 없습니다.", COMPARISON_NOT_COMPARABLE_SETS: "같은 세트의 실행끼리만 견줄 수 있습니다.", REQUEST_BODY_TOO_LARGE: "파일이 너무 큽니다(1MB까지).",
};
const CALLS_PER_PAIR = 20;
const MAX_CALLS = 5000;
const FILE_BYTES = 1024 * 1024;
const POLL_MS = 10_000;

const message = (error) => {
  if (error?.code === "COMPARISON_CASES_INVALID" && error.details) {
    const field = FIELD[error.details.field] ?? error.details.field;
    return error.details.case ? `${error.details.case}번째 사례의 「${field}」 값을 확인해 주세요.` : "사례는 1~200건이어야 합니다.";
  }
  return ERROR_TEXT[error?.code] ?? "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.";
};
const when = (value) => {
  if (!value) return "—";
  const at = new Date(value);
  const two = (number) => String(number).padStart(2, "0");
  return Number.isNaN(at.getTime()) ? "—" : `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}:${two(at.getMinutes())}`;
};
const seconds = (value) => `${Math.round(value)}초`;
const packageId = (item) => JSON.stringify([item.project_id, item.work_package_id]);
const packageName = (item) => (item ? `${item.project_name} · ${item.work_package_name}` : "");
const modelId = (item) => JSON.stringify([item.connection_id, item.model_id]);
const modelName = (item) => `${item.display_name} · ${item.model_id}`;
const emptyMarks = () => Object.fromEntries(SIDES.map((side) => [side, {}]));
const pairsOf = (run) => (run?.summary?.cases ?? []).flatMap((item) => item.rounds.map((round) => ({ caseId: item.case_id, ...round })));
const waits = (pair) => !pair.marked && pair.status === "ungraded";
const nextWaiting = (from, run) => {
  const all = pairsOf(run);
  const at = all.findIndex((item) => item.caseId === from.caseId && item.round === from.round);
  return [...all.slice(at + 1), ...all.slice(0, at + 1)].find(waits) ?? null;
};

function Dialog({ label, busy, onClose, className = "", children }) {
  return <div className="daon-scope-overlay"><DialogSection className={`connector-dialog comparison-dialog ${className}`} label={label} busy={busy} onClose={onClose}>{children}</DialogSection></div>;
}

// 누르면 기다리고, 실패하면 창을 닫지 않고 이유를 보인다.
function useSubmit() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);
  const submit = async (action) => {
    setPending(true);
    setError(null);
    try { await action(); } catch (failure) { setError(message(failure)); setPending(false); return failure; }
    return null;
  };
  return { pending, error, submit, settle: () => setPending(false) };
}

// 세트 가져오기와 고치기. 가져올 때도 같은 창에서 사례를 확인하고 저장한다.
function SetDialog({ initial, packages, onSave, onClose }) {
  const [name, setName] = useState(initial.name);
  const [chosen, setChosen] = useState(initial.package ? packageId(initial.package) : "");
  const [cases, setCases] = useState(initial.cases);
  const [at, setAt] = useState(0);
  const { pending, error, submit } = useSubmit();
  const shown = initial.package && !packages.some((item) => packageId(item) === packageId(initial.package)) ? [initial.package, ...packages] : packages;
  const current = cases[at];
  const title = initial.set_id ? "사례 고치기" : "사례 가져오기";
  const change = (patch) => setCases((rows) => rows.map((row, index) => (index === at ? { ...row, ...patch } : row)));
  const field = (id, rows, limit) => {
    const props = { "aria-label": FIELD[id], maxLength: limit, value: String(current[id] ?? ""), onChange: (event) => change({ [id]: event.target.value }) };
    return <label>{FIELD[id]}{rows ? <textarea rows={rows} {...props} /> : <input type="text" {...props} />}</label>;
  };
  const save = async () => {
    const target = shown.find((item) => packageId(item) === chosen);
    const failure = await submit(() => onSave({ name: name.trim(), package: { project_id: target.project_id, work_package_id: target.work_package_id },
      cases: cases.map((row) => ({ ...row, ...(Array.isArray(row.sources) ? { sources: row.sources.filter((item) => typeof item !== "string" || item.trim()) } : {}) })) }));
    if (failure?.details?.case) setAt(failure.details.case - 1);
  };
  return <Dialog label={title} busy={pending} onClose={onClose} className="comparison-set-dialog">
    <h3>{title}<InfoTip label="사례 저장">저장하면 새 판이 됩니다. 지난 실행은 그때의 사례와 정답을 그대로 씁니다.</InfoTip></h3>
    <div className="comparison-row">
      <label>세트 이름<input type="text" aria-label="세트 이름" maxLength={80} value={name} onChange={(event) => setName(event.target.value)} /></label>
      <label>업무 패키지<select aria-label="업무 패키지" value={chosen} onChange={(event) => setChosen(event.target.value)}>
        <option value="">고르기</option>{shown.map((item) => <option key={packageId(item)} value={packageId(item)}>{packageName(item)}</option>)}</select></label>
    </div>
    <div className="comparison-editor">
      <ul className="comparison-list" aria-label="사례 목록">{cases.map((row, index) => <li key={index}><button type="button" aria-current={index === at ? "true" : undefined} onClick={() => setAt(index)}>{String(row.id || "번호 없음")} · {String(row.group || "유형 없음")}</button></li>)}</ul>
      {current ? <div className="comparison-fields">
        <div className="comparison-row">{field("id", 0, 40)}{field("group", 0, 40)}</div>
        {field("question", 3, 4000)}{field("answer", 4, 4000)}{field("condition", 2, 2000)}
        <label><span>근거<InfoTip label="근거">한 줄에 하나씩, 10개까지 적습니다.</InfoTip></span><textarea aria-label="근거" rows={2} value={(Array.isArray(current.sources) ? current.sources : []).join("\n")} onChange={(event) => change({ sources: event.target.value.split("\n") })} /></label>
      </div> : <p>사례 없음</p>}
    </div>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions">
      <button type="button" disabled={pending || cases.length >= 200} onClick={() => { setCases((rows) => [...rows, { id: "", group: current?.group ?? "", question: "", answer: "", condition: "", sources: [] }]); setAt(cases.length); }}>사례 더하기</button>
      <button type="button" disabled={pending || !current} onClick={() => { setCases((rows) => rows.filter((_row, index) => index !== at)); setAt(Math.max(0, at - 1)); }}>이 사례 빼기</button>
      <span className="comparison-gap" />
      <button type="button" disabled={pending} onClick={onClose}>취소</button>
      <button type="button" disabled={pending || !name.trim() || !chosen || !cases.length} onClick={() => void save()}>{pending ? "저장 중…" : "저장"}</button>
    </div>
  </Dialog>;
}

function StartDialog({ set, model, rounds, last, onStart, onClose }) {
  const pairs = set.case_count * rounds;
  const [limit, setLimit] = useState(String(Math.min(MAX_CALLS, pairs * CALLS_PER_PAIR)));
  const { pending, error, submit } = useSubmit();
  // 지난 실행이 있으면 그때 걸린 시간으로, 없으면 넓게 잡아 말한다.
  const spent = last ? (new Date(last.finished_at) - new Date(last.started_at)) / 60_000 / last.done : 0;
  const minutes = spent > 0 ? `약 ${Math.max(1, Math.round(pairs * spent))}분` : `약 ${pairs}~${pairs * 3}분`;
  return <Dialog label="비교 시작 확인" busy={pending} onClose={onClose}>
    <h3>비교를 시작할까요?</h3>
    <dl className="comparison-facts">
      <div><dt>세트</dt><dd>{set.name} · {set.case_count}건</dd></div><div><dt>업무 패키지</dt><dd>{packageName(set.package)}</dd></div>
      <div><dt>모델</dt><dd>{model}</dd></div><div><dt>반복</dt><dd>{rounds}회</dd></div><div><dt>예상 시간</dt><dd>{minutes}</dd></div>
    </dl>
    <label><span>모델 호출 상한<InfoTip label="모델 호출 상한">모델을 이 횟수까지만 부릅니다. 닿으면 멈추고, 이어 돌릴 수 있습니다. 유료 모델이면 요금이 나옵니다.</InfoTip></span><input type="number" aria-label="모델 호출 상한" min={1} max={MAX_CALLS} value={limit} onChange={(event) => setLimit(event.target.value)} /></label>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions"><button type="button" disabled={pending} onClick={onClose}>취소</button>
      <button type="button" disabled={pending || !/^[1-9]\d{0,3}$/u.test(limit) || Number(limit) > MAX_CALLS} onClick={() => void submit(() => onStart(Number(limit)))}>{pending ? "시작하는 중…" : "시작"}</button></div>
  </Dialog>;
}

function ConfirmDialog({ title, text, action, onConfirm, onClose }) {
  const { pending, error, submit } = useSubmit();
  return <Dialog label={title} busy={pending} onClose={onClose}>
    <h3>{title}</h3><p>{text}</p>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions"><button type="button" disabled={pending} onClick={onClose}>취소</button><button type="button" disabled={pending} onClick={() => void submit(onConfirm)}>{action}</button></div>
  </Dialog>;
}

function Cited({ items }) {
  if (!items.length) return <p className="comparison-muted">근거 없음</p>;
  return <ul className="comparison-cited">{items.map((item, index) => <li key={index}><details><summary>{item.title || "제목 없음"}{item.page ? ` · ${item.page}쪽` : ""}</summary><p>{item.text}{item.cut ? "… (뒤는 저장하지 않음)" : ""}</p></details></li>)}</ul>;
}

function ArmFacts({ arm }) {
  const models = [...new Set(arm.calls.map((call) => call.reported || "확인 안 됨"))];
  return <dl className="comparison-facts">
    <div><dt>끝난 방식</dt><dd>{OUTCOME[arm.outcome] ?? arm.outcome}</dd></div><div><dt>걸린 시간</dt><dd>{seconds(arm.seconds)}</dd></div>
    <div><dt>모델 호출</dt><dd>{arm.calls.length}회{models.length ? ` · ${models.join(", ")}` : ""}</dd></div>
    <div><dt>지식 도구</dt><dd>{arm.tools.length ? arm.tools.map((tool) => `${tool.tool}${tool.ok ? "" : "(실패)"}`).join(", ") : "부르지 않음"}</dd></div>
  </dl>;
}

function JudgeDialog({ api, run, pair: target, onSaved, onNext, onClose }) {
  const [state, setState] = useState({ pair: null, error: null });
  const [marks, setMarks] = useState(emptyMarks);
  const [note, setNote] = useState("");
  const { pending, error, submit, settle } = useSubmit();
  const take = useCallback((pair) => { setState({ pair, error: null }); setMarks(pair.marks ?? emptyMarks()); setNote(pair.note ?? ""); }, []);
  useEffect(() => {
    let alive = true;
    api.pair(run.run_id, target.caseId, target.round).then((pair) => alive && take(pair), (failure) => alive && setState({ pair: null, error: message(failure) }));
    return () => { alive = false; };
  }, [api, run.run_id, target.caseId, target.round, take]);
  const { pair } = state;
  const full = SIDES.every((side) => ITEMS.every(([item]) => marks[side]?.[item]));
  const save = (next) => submit(async () => {
    const saved = await api.mark(run.run_id, target.caseId, target.round, marks, note);
    const fresh = await onSaved();
    if (next && onNext(fresh)) return;
    take(saved);
    settle();
  });
  const title = `${target.caseId}${run.rounds > 1 ? ` · ${target.round}회차` : ""}`;
  const choice = (side, item, label) => <fieldset key={item}><legend>{label}</legend>{SCORES.map(([value, text]) => <label key={value}>
    <input type="radio" name={`${side}-${item}`} aria-label={`${side} ${label} ${text}`} disabled={pending} checked={marks[side]?.[item] === value} onChange={() => setMarks((all) => ({ ...all, [side]: { ...all[side], [item]: value } }))} />{text}</label>)}</fieldset>;
  return <Dialog label={`판정 ${title}`} busy={pending} onClose={onClose} className="comparison-judge">
    <h3>{title}{pair ? <span className="connector-badge">{pair.group}</span> : null}{pair?.result ? <span className="connector-badge">{STATUS[pair.result]}</span> : null}</h3>
    <div className="comparison-judge-body">
      {state.error ? <p role="alert">{state.error}</p> : null}{!pair && !state.error ? <p role="status">불러오는 중…</p> : null}
      {pair ? <>
        <dl className="comparison-facts comparison-key"><div><dt>질문</dt><dd>{pair.question}</dd></div><div><dt>정답</dt><dd>{pair.answer || "—"}</dd></div><div><dt>조건</dt><dd>{pair.condition || "—"}</dd></div>
          <div><dt>근거</dt><dd>{pair.sources.length ? pair.sources.join(", ") : "—"}</dd></div></dl>
        {pair.status !== "comparable" ? <p role="status">{STATUS[pair.status]}: {pair.reasons.join(", ")}</p> : null}
        <div className="comparison-sides">{pair.sides ? SIDES.map((side) => <section key={side} aria-label={`답 ${side}`}>
          <h4>{side}{pair.revealed ? <span className="connector-badge">{Object.fromEntries(ARMS)[pair.side_arms[side]]}</span> : null}</h4>
          <p className="comparison-answer">{pair.sides[side].answer}</p>
          <Cited items={pair.sides[side].cited} />
          {pair.revealed ? <ArmFacts arm={pair.arms[pair.side_arms[side]]} /> : null}
          {ITEMS.map(([item, label]) => choice(side, item, label))}
        </section>) : ARMS.map(([arm, label]) => <section key={arm} aria-label={label}><h4>{label}</h4><p className="comparison-answer">{pair.arms[arm].answer || "답 없음"}</p><Cited items={pair.arms[arm].cited} /><ArmFacts arm={pair.arms[arm]} /></section>)}</div>
        {pair.sides ? <label>메모<textarea aria-label="메모" rows={2} maxLength={2000} value={note} onChange={(event) => setNote(event.target.value)} /></label> : null}
        {pair.revealed ? <p className="comparison-muted">{pair.guessable ? "갈래를 짐작할 수 있던 쌍" : "가린 채 판정한 쌍"}{pair.unblinded ? " · 갈래를 본 뒤 고침" : ""}</p> : null}
      </> : null}
    </div>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions"><button type="button" disabled={pending} onClick={onClose}>닫기</button>
      {pair?.sides ? <><button type="button" disabled={pending || !full} onClick={() => void save(false)}>저장</button><button type="button" disabled={pending || !full} onClick={() => void save(true)}>저장하고 다음</button></> : null}</div>
  </Dialog>;
}

function Table({ heads, children }) {
  return <div className="comparison-scroll"><table className="connectors-table comparison-table"><thead><tr>{heads.map((head) => <th key={head} scope="col">{head}</th>)}</tr></thead><tbody>{children}</tbody></table></div>;
}

function Summary({ run, onOpen }) {
  const { groups, cases, editions, blind, guessable, unblinded } = run.summary;
  const worse = cases.filter((item) => item.status === "worse");
  const won = (item) => item.rounds.filter((round) => round.status === "improved").length;
  return <>
    <h3>유형별 결과<InfoTip label="유형별 결과">전체 합계는 만들지 않습니다. 반복한 사례는 하나로 모아 셉니다. 비교 불가와 측정 불가는 나아짐·나빠짐을 셀 때 빠집니다.</InfoTip></h3>
    <Table heads={["유형", "사례", "나아짐", "나빠짐", "같음(만점)", "같음(아님)", "판정 안 됨", "비교 불가", "측정 불가", "시간 중앙값"]}>{groups.map((group) => <tr key={group.group}>
      <th scope="row">{group.group}{group.verdict ? <small>{group.verdict}</small> : null}{Object.keys(group.excluded).length ? <small>{Object.entries(group.excluded).map(([reason, count]) => `${reason} ${count}`).join(", ")}</small> : null}</th>
      <td>{group.cases}</td>{["improved", "worse", "both_right", "same_short", "ungraded", "not_comparable", "unmeasured"].map((id) => <td key={id}>{group[id]}</td>)}
      <td>{group.seconds ? ARMS.map(([arm, label]) => <small key={arm}>{label} {seconds(group.seconds[arm])}</small>) : "—"}</td></tr>)}</Table>
    <p className="comparison-muted">판정: 가림 {blind} · 짐작 가능 {guessable} · 본 뒤 고침 {unblinded}{editions.length > 1 ? ` · 지식 판본이 바뀜(${editions.join("·")}쌍)` : ""}</p>
    {worse.length ? <><h3>나빠진 사례</h3><ul className="comparison-worse">{worse.map((item) => <li key={item.case_id}>{item.case_id} · {item.question}</li>)}</ul></> : null}
    <h3>사례</h3>
    <Table heads={["번호", "유형", "질문", "결과", run.rounds > 1 ? "회차" : "열기"]}>{cases.map((item) => <tr key={item.case_id}><td>{item.case_id}</td><td>{item.group}</td><td className="comparison-question">{item.question}</td>
      <td>{item.status ? STATUS[item.status] : "아직"}{item.rounds.length > 1 && won(item) ? <small>{item.rounds.length}회 중 나아짐 {won(item)}</small> : null}</td>
      <td>{item.rounds.map((round) => <button key={round.round} type="button" aria-label={`${item.case_id} ${round.round}회차 ${STATUS[round.status]} 열기`} title={round.reasons.join(", ") || undefined}
        className={`comparison-chip status-${round.status}`} onClick={() => onOpen({ caseId: item.case_id, round: round.round })}>{round.marked && round.status === "ungraded" ? "판정 저장됨" : STATUS[round.status]}</button>)}</td></tr>)}</Table>
  </>;
}

function Changes({ api, run, runs }) {
  const before = runs.filter((item) => item.set_id === run.set_id && item.run_id !== run.run_id && item.state === "done" && item.created_at < run.created_at);
  const [chosen, setChosen] = useState("");
  const [state, setState] = useState(null);
  useEffect(() => {
    setState(null);
    if (!chosen) return undefined;
    let alive = true;
    api.changes(run.run_id, chosen).then((data) => alive && setState({ data }), (failure) => alive && setState({ error: message(failure) }));
    return () => { alive = false; };
  }, [api, chosen, run.run_id, run.marked]);
  if (!before.length) return null;
  const label = (status) => (status ? STATUS[status] : "아직");
  const data = state?.data;
  const moved = data ? [data.added.length ? `더한 사례 ${data.added.join(", ")}` : "", data.removed.length ? `뺀 사례 ${data.removed.join(", ")}` : ""].filter(Boolean).join(" · ") : "";
  return <>
    <h3>앞 실행과 견주기</h3>
    <select aria-label="견줄 앞 실행" value={chosen} onChange={(event) => setChosen(event.target.value)}><option value="">고르기</option>{before.map((item) => <option key={item.run_id} value={item.run_id}>{when(item.created_at)} · {item.model.label}</option>)}</select>
    {state?.error ? <p role="alert">{state.error}</p> : null}
    {data ? <>{data.same_model ? null : <p role="status">모델이나 설정이 다른 실행입니다.</p>}
      <Table heads={["번호", "앞 결과", "이번 결과"]}>{data.rows.map((row) => <tr key={row.case_id}><td>{row.case_id}</td>
        {row.changed_case ? <td colSpan={2}>질문이나 정답이 바뀌어 견주지 않음</td> : <><td>{label(row.before)}</td><td>{label(row.after)}</td></>}</tr>)}</Table>
      {moved ? <p className="comparison-muted">{moved}</p> : null}</> : null}
  </>;
}

export function AnswerComparisonPane({ api }) {
  const [state, setState] = useState({ status: "loading", error: null });
  const [options, setOptions] = useState({ status: "loading", packages: [], models: [], default_model: null, problems: [] });
  const [sets, setSets] = useState([]);
  const [runs, setRuns] = useState([]);
  const [run, setRun] = useState(null);
  const [runId, setRunId] = useState(null);
  const [setId, setSetId] = useState("");
  const [model, setModel] = useState("");
  const [level, setLevel] = useState("");
  const [rounds, setRounds] = useState(1);
  const [dialog, setDialog] = useState(null); // { type: "set" | "start" | "confirm" | "judge", … }
  const [notice, setNotice] = useState(null);
  const file = useRef(null);
  const opened = useRef(null);
  opened.current = runId;

  const readRun = useCallback(async (id) => {
    const found = await api.readRun(id);
    const { summary: _summary, ...row } = found;
    if (opened.current === id) setRun(found);
    setRuns((all) => all.map((item) => (item.run_id === id ? row : item)));
    return found;
  }, [api]);
  const reload = useCallback(async () => {
    const [nextSets, nextRuns] = await Promise.all([api.sets(), api.runs()]);
    setSets(nextSets);
    setRuns(nextRuns);
    setSetId((id) => (nextSets.some((item) => item.set_id === id) ? id : nextSets[0]?.set_id ?? ""));
    setRunId((id) => (nextRuns.some((item) => item.run_id === id) ? id : nextRuns[0]?.run_id ?? null));
  }, [api]);
  const load = useCallback(async () => {
    setState({ status: "loading", error: null });
    try { await reload(); } catch (error) {
      setState({ status: error?.status === 403 ? "forbidden" : error?.status === 404 ? "off" : "error", error: message(error) });
      return;
    }
    setState({ status: "ready", error: null });
    try { setOptions({ status: "ready", ...await api.options() }); } catch (error) { setOptions((old) => ({ ...old, status: "error", error: message(error) })); }
  }, [api, reload]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    setRun(null);
    if (runId) readRun(runId).catch((error) => setNotice(message(error)));
  }, [runId, readRun]);
  const busy = run ? ACTIVE.has(run.state) : false;
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(() => { if (globalThis.document?.visibilityState !== "hidden") void readRun(runId).catch(() => {}); }, POLL_MS);
    return () => clearInterval(timer);
  }, [busy, runId, readRun]);

  const close = () => setDialog(null);
  const openPair = (pair) => setDialog({ type: "judge", pair });
  const confirm = (title, text, action, call, done = null) => setDialog({ type: "confirm", title, text, action, call: async () => {
    await call();
    close();
    setNotice(done);
    await reload();
    if (opened.current) await readRun(opened.current).catch(() => {});
  } });
  const pick = async (event) => {
    const chosen = event.target.files?.[0];
    event.target.value = "";
    if (!chosen) return;
    setNotice(null);
    if (chosen.size > FILE_BYTES) { setNotice("파일이 너무 큽니다(1MB까지)."); return; }
    let raw;
    try { raw = JSON.parse((await chosen.text()).replace(/^\uFEFF/u, "")); } catch { setNotice("JSON 파일이 아닙니다."); return; }
    const rows = Array.isArray(raw) ? raw : raw?.cases;
    if (!Array.isArray(rows) || !rows.length || rows.some((row) => row === null || typeof row !== "object" || Array.isArray(row))) { setNotice("파일에서 사례를 찾지 못했습니다."); return; }
    setDialog({ type: "set", requestId: api.newRequestId(), initial: { name: typeof raw.name === "string" ? raw.name.slice(0, 80) : chosen.name.replace(/\.json$/iu, "").slice(0, 80), package: null, cases: rows } });
  };
  const saveSet = async (body) => {
    const { initial, requestId } = dialog;
    const saved = initial.set_id ? await api.updateSet(initial.set_id, initial.version, body) : await api.createSet(body, requestId);
    close();
    await reload();
    setSetId(saved.set_id);
  };
  const start = async (limit) => {
    const started = await api.start({ set_id: setId, rounds, call_limit: limit,
      model: chosenModel ? { connection_id: chosenModel.connection_id, model_id: chosenModel.model_id, reasoning_level: level || null } : null }, dialog.requestId);
    close();
    await reload();
    setRunId(started.run_id);
  };
  const editSet = async () => {
    setNotice(null);
    try { setDialog({ type: "set", initial: await api.readSet(setId) }); } catch (error) { setNotice(message(error)); }
  };
  const download = async () => {
    setNotice(null);
    try {
      const data = await api.exportRun(run.run_id);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      link.download = `답변비교-${when(run.created_at).replace(/[: ]/gu, "-")}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) { setNotice(message(error)); }
  };

  if (state.status !== "ready") return <section className="connectors-pane" aria-labelledby="comparison-title"><header className="connectors-header"><h2 id="comparison-title">답변 비교</h2></header>
    {state.status === "loading" ? <p role="status">불러오는 중…</p> : null}{state.status === "forbidden" ? <p role="alert">관리자만 쓸 수 있습니다.</p> : null}{state.status === "off" ? <p role="status">꺼져 있는 기능입니다.</p> : null}
    {state.status === "error" ? <><p role="alert">{state.error}</p><div><button type="button" onClick={() => void load()}>다시 시도</button></div></> : null}</section>;

  const chosenSet = sets.find((item) => item.set_id === setId);
  const chosenModel = options.models.find((item) => modelId(item) === model);
  const defaultModel = options.default_model ? options.models.find((item) => modelId(item) === modelId(options.default_model)) : undefined;
  const defaultText = defaultModel ? `기본(${modelName(defaultModel)})` : options.status === "loading" ? "읽는 중…" : "기본 모델 없음";
  const running = runs.some((item) => ACTIVE.has(item.state));
  const ready = options.status === "ready" && !options.problems.length && Boolean(chosenModel ?? defaultModel);
  return <section className="connectors-pane comparison-pane" aria-labelledby="comparison-title">
    <header className="connectors-header"><h2 id="comparison-title">답변 비교<InfoTip label="답변 비교">같은 질문을 승인 문서만으로 한 번, 온톨로지·규칙까지 써서 한 번 답하게 하고, 사람이 어느 쪽인지 모르는 채 내용·근거·조건을 판정합니다.</InfoTip></h2>
      <div className="comparison-actions"><input ref={file} type="file" accept=".json,application/json" hidden aria-label="사례 파일" onChange={(event) => void pick(event)} /><button type="button" onClick={() => file.current?.click()}>사례 가져오기</button></div></header>
    <div className="comparison-start">
      <label>사례 세트<select aria-label="사례 세트" value={setId} disabled={!sets.length} onChange={(event) => setSetId(event.target.value)}>{sets.length ? sets.map((item) => <option key={item.set_id} value={item.set_id}>{item.name} · {item.case_count}건</option>) : <option value="">없음</option>}</select></label>
      <label>모델<select aria-label="모델" value={model} onChange={(event) => { setModel(event.target.value); setLevel(""); }}><option value="">{defaultText}</option>{options.models.map((item) => <option key={modelId(item)} value={modelId(item)}>{modelName(item)}</option>)}</select></label>
      {chosenModel?.reasoning_levels?.length ? <label>추론<select aria-label="추론" value={level} onChange={(event) => setLevel(event.target.value)}><option value="">모델 기본값</option>{chosenModel.reasoning_levels.map((item) => <option key={item} value={item}>{item}</option>)}</select></label> : null}
      <label><span>반복<InfoTip label="반복">같은 사례를 여러 번 돌려 우연한 차이를 줄입니다. 요약에서는 사례마다 하나로 모아 셉니다.</InfoTip></span><select aria-label="반복" value={rounds} onChange={(event) => setRounds(Number(event.target.value))}>{[1, 2, 3].map((count) => <option key={count} value={count}>{count}회</option>)}</select></label>
      <div className="comparison-actions">
        <button type="button" disabled={!chosenSet} onClick={() => void editSet()}>사례 고치기</button>
        <button type="button" disabled={!chosenSet} onClick={() => confirm("세트를 지울까요?", `「${chosenSet.name}」 세트를 지웁니다. 지난 실행과 결과는 남습니다.`, "지우기", () => api.deleteSet(setId), "세트를 지웠습니다.")}>세트 지우기</button>
        <button type="button" className="comparison-primary" disabled={!chosenSet || !ready || running} onClick={() => setDialog({ type: "start", requestId: api.newRequestId() })}>비교 시작</button>
      </div>
    </div>
    {chosenSet ? <p className="comparison-muted">업무 패키지: {packageName(chosenSet.package)}</p> : null}
    {options.status === "error" ? <p role="alert">{options.error}</p> : options.problems.map((code) => <p key={code} role="alert">{ERROR_TEXT[code]}</p>)}
    {notice ? <p role="status" className="context-selection-status">{notice}</p> : null}
    <div className="comparison-columns">
      <nav aria-label="실행 목록" className="comparison-runs">{runs.length ? <ul className="comparison-list">{runs.map((item) => <li key={item.run_id}><button type="button" aria-current={item.run_id === runId ? "true" : undefined} onClick={() => setRunId(item.run_id)}>
        <strong>{when(item.created_at)}</strong><small>{item.name}</small><small>{item.model.label}</small><small>{STATE[item.state]} {item.done}/{item.total} · 판정 {item.marked}</small></button></li>)}</ul> : <p>실행 없음</p>}</nav>
      <div className="comparison-detail">{!runId ? <p>결과 없음<InfoTip label="시작하는 방법">{sets.length ? "「비교 시작」을 누르면 여기에 결과가 나옵니다." : "「사례 가져오기」로 질문과 정답이 든 JSON 파일을 먼저 넣습니다."}</InfoTip></p> : !run ? <p role="status">불러오는 중…</p> : <>
        <div className="comparison-run-head"><p role="status"><strong>{STATE[run.state]}</strong> {run.done}/{run.total}쌍 · 모델 호출 {run.calls}/{run.call_limit}회 · 판정 기다림 {run.summary.waiting}{run.reason ? ` · ${REASON[run.reason] ?? "실행 오류"}` : ""}{run.waiting_for_worker ? " · 작업자가 아직 잡지 않음" : ""}</p>
          <div className="comparison-actions">
            {run.summary.waiting ? <button type="button" onClick={() => openPair(pairsOf(run).find(waits))}>판정하기</button> : null}
            {busy && run.state !== "stopping" ? <button type="button" onClick={() => confirm("비교를 멈출까요?", "끝난 쌍의 결과는 남고, 나중에 이어 돌릴 수 있습니다.", "멈추기", () => api.stop(run.run_id))}>멈추기</button> : null}
            {!busy && run.done < run.total ? <button type="button" disabled={running} onClick={() => confirm("이어 돌릴까요?", `남은 ${run.total - run.done}쌍을 돌립니다. 모델을 다시 부릅니다.`, "이어 돌리기", () => api.resume(run.run_id))}>이어 돌리기</button> : null}
            {!busy && run.summary.retryable ? <button type="button" disabled={running} onClick={() => confirm("재지 못한 쌍을 다시 돌릴까요?", `오류나 확인 실패로 재지 못한 ${run.summary.retryable}쌍을 다시 돌립니다. 모델을 다시 부릅니다.`, "다시 돌리기", () => api.retry(run.run_id))}>재지 못한 것만 다시</button> : null}
            <button type="button" onClick={() => void download()}>내려받기</button>
            {busy ? null : <button type="button" onClick={() => confirm("실행을 지울까요?", "이 실행의 답과 판정이 모두 지워집니다. 되돌릴 수 없습니다.", "지우기", () => api.deleteRun(run.run_id), "실행을 지웠습니다.")}>실행 지우기</button>}
          </div></div>
        <Summary run={run} onOpen={openPair} />
        <Changes key={run.run_id} api={api} run={run} runs={runs} />
      </>}</div>
    </div>
    {dialog?.type === "set" ? <SetDialog initial={dialog.initial} packages={options.packages} onSave={saveSet} onClose={close} /> : null}
    {dialog?.type === "start" && chosenSet ? <StartDialog set={chosenSet} model={chosenModel ? `${modelName(chosenModel)}${level ? ` · 추론 ${level}` : ""}` : defaultText} rounds={rounds} onStart={start} onClose={close}
      last={runs.find((item) => item.state === "done" && item.done > 0 && item.started_at && item.finished_at)} /> : null}
    {dialog?.type === "confirm" ? <ConfirmDialog title={dialog.title} text={dialog.text} action={dialog.action} onConfirm={dialog.call} onClose={close} /> : null}
    {dialog?.type === "judge" && run ? <JudgeDialog key={`${dialog.pair.caseId}/${dialog.pair.round}`} api={api} run={run} pair={dialog.pair} onClose={close} onSaved={() => readRun(run.run_id)}
      onNext={(fresh) => { const next = nextWaiting(dialog.pair, fresh); if (next) openPair(next); return Boolean(next); }} /> : null}
  </section>;
}

export default AnswerComparisonPane;
