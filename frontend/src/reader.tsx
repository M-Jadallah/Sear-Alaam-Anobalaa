import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  Minus,
  Plus,
  BookOpen,
  Copy,
  Check,
} from "lucide-react";
import { fetchApi, useApi, number, params } from "./api";
import type { List, Row, ReadingView } from "./api";
import { LoadState, Notice, PageTitle, Pagination, Status, reviewStageLabel } from "./components";

import { ManualTag } from "./manual-tag";
import { FormattedText, citationFor } from "./formatted-text";
import { PilotReader, PilotTopicsPanel } from './pilot-reader';
import { usableDiacritics, vocalizedRunText } from './diacritics-text';
import { useAuth } from './auth';
import type { PilotPresentation, PilotTopics } from './pilot-types';

interface ReaderWindow extends ReadingView {
  window?: { first: number; last: number; total: number; previous_at: number | null; next_at: number | null };
  text_original?: string;
  presentation?: PilotPresentation;
  warning?: string;
}

type ReadingMode = "formatted" | "raw";

function offsetParam(query: URLSearchParams, key: string) {
  const value = query.get(key);
  if (value === null || !/^\d+$/.test(value)) return undefined;
  const offset = Number(value);
  return Number.isSafeInteger(offset) ? offset : undefined;
}

function WindowNavigation({ range, query, label }: {
  range: NonNullable<ReaderWindow["window"]>;
  query: URLSearchParams;
  label: string;
}) {
  const linkTo = (at: number) => {
    const next = new URLSearchParams(query);
    next.set("at", String(at));
    return "?" + next.toString();
  };
  return (
    <nav className="reader-window-pagination" aria-label={label}>
      {range.previous_at !== null
        ? <Link to={linkTo(range.previous_at)}><ArrowRight size={17} /> الجزء السابق</Link>
        : <span />}
      <span>
        {range.first === range.last ? `الجزء ${number(range.first)}` : `الأجزاء ${number(range.first)} إلى ${number(range.last)}`} من {number(range.total)}
      </span>
      {range.next_at !== null
        ? <Link to={linkTo(range.next_at)}>الجزء التالي <ArrowLeft size={17} /></Link>
        : <span />}
    </nav>
  );
}

export function ReaderPage({ section = false }: { section?: boolean }) {
  const { session } = useAuth();
  const { id } = useParams();
  const [query] = useSearchParams();
  const [fontSize, setFontSize] = useState(23);
  const [showSegments, setShowSegments] = useState(false);
  const content = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState<ReadingMode>(() => {
    try {
      return localStorage.getItem("siyar-reading-mode-v1") === "raw"
        ? "raw"
        : "formatted";
    } catch {
      return "formatted";
    }
  });
  const [copied, setCopied] = useState("");
  const [showAddedDiacritics, setShowAddedDiacritics] = useState(() => {
    try { return localStorage.getItem('siyar-added-diacritics-v1') !== 'off'; }
    catch { return true; }
  });
  const [copyError, setCopyError] = useState("");
  const [copying, setCopying] = useState(false);
  const [completeView, setCompleteView] = useState<{path: string; modes: Partial<Record<ReadingMode, ReaderWindow>>}>();
  const [segmentPage, setSegmentPage] = useState(1);
  const [topicsPage, setTopicsPage] = useState<{ id: string | undefined; page: number } | null>(null);
  const [manual, setManual] = useState<Row | null>(null);
  useEffect(() => {
    setSegmentPage(1);
    setShowSegments(false);
    setManual(null);
  }, [id, section]);
  const path = `/api/${section ? "sections" : "biographies"}/${id}`;
  const detail = useApi<Row>(`${path}?include_text=false`);
  const start = offsetParam(query, "start");
  const end = offsetParam(query, "end");
  const at = offsetParam(query, "at");
  const hasWitness = start !== undefined && end !== undefined && end > start;
  const cached = completeView?.path === path ? completeView.modes[mode] : undefined;
  const loadingWindow = useApi<ReaderWindow>(cached ? null : `${path}/reading-view?${params({
    window: "true", mode, at: at ?? (hasWitness ? start : undefined),
    through: at === undefined && hasWitness ? end : undefined,
  })}`);
  const received = loadingWindow.data;
  useEffect(() => {
    if (received?.presentation || received?.window?.total === 1)
      setCompleteView(current => ({ path, modes: { ...(current?.path === path ? current.modes : {}), [mode]: received } }));
  }, [received, path, mode]);
  const reading = cached ? { data: cached, loading: false } : loadingWindow;
  const pilot = reading.data?.presentation;
  const showTopics = !section && topicsPage !== null && topicsPage.id === id;
  const topicPage = showTopics ? topicsPage.page : 1;
  const pilotTopics = useApi<PilotTopics>(showTopics ? `${path}/topics?page=${topicPage}` : null);
  const segments = useApi<List>(
    !section && showSegments
      ? `/api/biographies/${id}/segments?page_size=20&page=${segmentPage}`
      : null,
  );
  const data = detail.data;
  const view = pilot?.reading_view ?? (reading.data?.blocks ? reading.data : undefined);
  const headingBlock = view?.source_char_start === data?.source_char_start
    ? view?.blocks.find(block => block.type === 'heading')
    : undefined;
  const addedDiacriticsActive = showAddedDiacritics && usableDiacritics(pilot?.diacritics);
  const displayHeading = mode === 'formatted' && headingBlock
    ? headingBlock.runs.filter(run => run.type === 'text' || run.type === 'virtual_space').map(run => addedDiacriticsActive ? vocalizedRunText(run, pilot!.diacritics!.insertions) : run.text).join('')
    : data?.heading;
  const raw = reading.data?.text_original;
  const window = reading.data?.window;
  const highlighted = hasWitness && data?.source_char_start !== undefined && data.source_char_end !== undefined
    && start >= data.source_char_start && end <= data.source_char_end;
  const rawStart = reading.data?.source_char_start ?? 0;
  const rawEnd = reading.data?.source_char_end ?? 0;
  const rawHighlighted = raw !== undefined && highlighted && start < rawEnd && end > rawStart;
  const points = rawHighlighted ? Array.from(raw) : [];
  useEffect(() => {
    let cancelled = false;
    if (data && reading.data && (highlighted || at !== undefined))
      void document.fonts.ready.then(() => {
        if (cancelled) return;
        if (highlighted && at === undefined) {
          const target = content.current?.querySelector("mark");
          if (target) target.scrollIntoView({ block: "center", behavior: "instant" });
          return;
        }
        content.current?.previousElementSibling?.scrollIntoView({ block: "start", behavior: "instant" });
      });
    return () => {
      cancelled = true;
    };
  }, [data, reading.data, at, highlighted, start, end, showAddedDiacritics]);
  const chooseMode = (value: ReadingMode) => {
    setMode(value);
    try {
      localStorage.setItem("siyar-reading-mode-v1", value);
    } catch {
      /* Reading remains available when storage is restricted. */
    }
  };
  const copy = async (kind: ReadingMode) => {
    setCopying(true);
    try {
      const ready = kind === "raw"
        ? window?.total === 1 ? raw : undefined
        : (addedDiacriticsActive ? pilot?.vocalized_plain_text : undefined) ?? pilot?.plain_text
          ?? (window?.total === 1 && view
            ? view.blocks.map(block => block.runs
              .filter(run => run.type === "text" || run.type === "virtual_space")
              .map(run => run.text).join("")).filter(Boolean).join("\n\n")
            : undefined);
      const withCitation = (text: string) => kind === "raw" ? text : `${text}\n\n${citationFor(data)}`;
      if (ready !== undefined) {
        await navigator.clipboard.writeText(withCitation(ready));
      } else if (navigator.clipboard) {
        const request = fetchApi<{ plain_text?: string; text_original?: string }>(
          `${path}/reading-view?${params({ mode: kind, plain_only: "true", added_diacritics: section ? undefined : String(showAddedDiacritics) })}`,
        ).then(result => {
          const text = kind === "raw" ? result.text_original : result.plain_text;
          if (typeof text !== "string") throw new Error("نص النسخ غير متاح.");
          return withCitation(text);
        });
        if (navigator.clipboard.write && typeof ClipboardItem !== "undefined") {
          // Keep the click's clipboard permission while the full text loads.
          await navigator.clipboard.write([new ClipboardItem({ "text/plain": request.then(text => new Blob([text], { type: "text/plain" })) })]);
        } else {
          await navigator.clipboard.writeText(await request);
        }
      } else throw new Error("الحافظة غير متاحة.");
      setCopied(kind);
      setCopyError("");
      setTimeout(() => setCopied(""), 2000);
    } catch {
      setCopyError("تعذر النسخ في هذا المتصفح.");
    } finally {
      setCopying(false);
    }
  };
  const chooseAddedDiacritics = (value: boolean) => {
    setShowAddedDiacritics(value);
    try { localStorage.setItem('siyar-added-diacritics-v1', value ? 'on' : 'off'); }
    catch { /* The in-memory preference still works when storage is blocked. */ }
  };
  useEffect(() => {
    if (!hasWitness && at === undefined) globalThis.scrollTo({ top: 0 });
  }, [id, section, hasWitness, at]);
  return (
    <>
      <Link
        className="text-link back"
        to={section ? "/source" : "/people?view=biographies"}
      >
        {section ? "الأقسام الأصلية" : "فهرس التراجم"}
        <ArrowLeft size={16} />
      </Link>
      <LoadState {...detail} />
      {data && (
        <>
          <PageTitle title={displayHeading?.trim() || data.heading || "النص الأصلي"}>
            قراءة منسّقة مرتبطة بالأصل؛ يمكنك إظهار النص الخام وعلاماته في أي
            وقت.
          </PageTitle>
          {data.title_label_kind === "candidate" && <Notice>
            <strong>تسمية مقترحة من أول الترجمة</strong>
            <p><Link to={`/reader/${id}?start=${data.title_label_start}&end=${data.title_label_end}`}>{data.title_label}</Link></p>
          </Notice>}
          {pilot && <p className="pilot-trial-label">{pilot.batch_id && !pilot.batch_id.startsWith('legacy-first-five:') ? `دفعة تحريرية${pilot.batch_label ? `: ${pilot.batch_label}` : ''}` : 'تجربة تنسيق وفهرسة للتراجم الخمس الأولى'} · الترتيب التحريري ومقترحات الموضوعات قيد مراجعتك</p>}
          {!section && data.reading_status && (
            <p className="muted small" data-testid="biography-reading-status">
              حالة القراءة:{" "}
              {data.reading_status === "vocalized"
                ? "طبقة قراءة وتشكيل تحريري"
                : data.reading_status === "editorial"
                  ? "طبقة قراءة محرَّرة"
                  : "نصّ المصدر. التحرير السياقي والتشكيل الإضافي قيد التوسّع"}
              {typeof data.uncertain_words === "number" && (
                data.uncertain_words > 0
                  ? ` · ${number(data.uncertain_words)} كلمة ملتبسة`
                  : " · لا كلمات ملتبسة"
              )}
              {data.review_stage && ` · مرحلة المراجعة: ${reviewStageLabel(data.review_stage)}`}
              .
            </p>
          )}
          {(pilot?.warning ?? reading.data?.warning) && <Notice>{pilot?.warning ?? reading.data?.warning}</Notice>}
          <div className="reader-layout">
            <article className="reader-paper">
              <div className="reader-toolbar">
                <span>
                  <BookOpen size={19} />
                  {mode === "formatted" ? "قراءة منسّقة" : "النص الأصلي"}
                </span>
                <div
                  className="reader-modes"
                  role="group"
                  aria-label="وضع القراءة"
                >
                  <button
                    aria-pressed={mode === "formatted"}
                    className={mode === "formatted" ? "selected" : ""}
                    onClick={() => chooseMode("formatted")}
                  >
                    قراءة منسّقة
                  </button>
                  <button
                    aria-pressed={mode === "raw"}
                    className={mode === "raw" ? "selected" : ""}
                    onClick={() => chooseMode("raw")}
                  >
                    النص الأصلي
                  </button>
                </div>
                <div>
                  <button
                    aria-label="تصغير الخط"
                    className="icon-button"
                    disabled={fontSize <= 17}
                    onClick={() => setFontSize((n) => n - 2)}
                  >
                    <Minus size={18} />
                  </button>
                  <span>{number(fontSize)}</span>
                  <button
                    aria-label="تكبير الخط"
                    className="icon-button"
                    disabled={fontSize >= 35}
                    onClick={() => setFontSize((n) => n + 2)}
                  >
                    <Plus size={18} />
                  </button>
                </div>
              </div>
              {window && window.total > 1 && <WindowNavigation range={window} query={query} label="أجزاء النص قبل القراءة" />}
              <div
                ref={content}
                style={{ fontSize }}
                className="reader-content"
              >
                <LoadState {...reading} />
                {mode === "formatted" && view && (pilot
                  ? <PilotReader key={`${id}-${pilot.revision}-${pilot.presentation_revision ?? 'original-pilot'}`} presentation={pilot} view={view} start={highlighted ? start : undefined} end={highlighted ? end : undefined} showAddedDiacritics={showAddedDiacritics} onAddedDiacriticsChange={chooseAddedDiacritics} />
                  : <FormattedText view={view} start={highlighted ? start : undefined} end={highlighted ? end : undefined} />
                )}
                {mode === "raw" && raw !== undefined && (
                  <pre
                    data-testid="original-text"
                    className="original-text"
                    style={{ fontSize }}
                  >
                    {rawHighlighted ? (
                      <>
                        {points.slice(0, Math.max(0, start - rawStart)).join("")}
                        <mark data-source-start={Math.max(start, rawStart)} data-source-end={Math.min(end, rawEnd)}>
                          {points.slice(Math.max(0, start - rawStart), end - rawStart).join("")}
                        </mark>
                        {points.slice(end - rawStart).join("")}
                      </>
                    ) : (
                      raw
                    )}
                  </pre>
                )}
              </div>
              {window && window.total > 1 && <WindowNavigation range={window} query={query} label="أجزاء النص بعد القراءة" />}
              <div className="reader-copy">
                <button
                  className="button subtle"
                  disabled={!reading.data || copying}
                  onClick={() => void copy("formatted")}
                >
                  {copied === "formatted" ? (
                    <Check size={16} />
                  ) : (
                    <Copy size={16} />
                  )}
                  نسخ النص مع المرجع
                </button>
                <button
                  className="button subtle"
                  disabled={copying}
                  onClick={() => void copy("raw")}
                >
                  {copied === "raw" ? <Check size={16} /> : <Copy size={16} />}
                  نسخ الأصل الحرفي
                </button>
                {copyError && (
                  <span role="status" className="form-error">
                    {copyError}
                  </span>
                )}
              </div>
              <div className="reader-pagination">
                {data.previous_id ? (
                  <Link
                    to={`/${section ? "sections" : "reader"}/${data.previous_id}`}
                  >
                    <ArrowRight size={17} />
                    السابق
                  </Link>
                ) : (
                  <span />
                )}
                {data.next_id && (
                  <Link
                    to={`/${section ? "sections" : "reader"}/${data.next_id}`}
                  >
                    التالي
                    <ArrowLeft size={17} />
                  </Link>
                )}
              </div>
            </article>
            <aside className="reader-meta">
              <section className="panel">
                <h2>موضع النص</h2>
                <dl>
                  <dt>معرّف المصدر</dt>
                  <dd>{number(data.source_id)}</dd>
                  {data.source_ordinal && <><dt>ترتيب الترجمة</dt><dd>{number(data.source_ordinal)}</dd></>}
                  <dt>النطاق الأصلي</dt>
                  <dd dir="ltr" className="mono">
                    [{data.source_char_start}, {data.source_char_end})
                  </dd>
                  <dt>إحالة OpenITI</dt>
                  <dd>
                    <bdi>
                      {data.first_page_marker ??
                        data.page_marker ??
                        "غير متحققة"}
                    </bdi>
                    {data.last_page_marker && data.last_page_marker !== data.first_page_marker && <> إلى <bdi>{data.last_page_marker}</bdi></>}
                  </dd>
                  <dt>حالة الاستخراج</dt>
                  <dd>
                    <Status value={data.extraction_status} />
                  </dd>
                </dl>
                {data.subject_person_id && (
                  <Link
                    className="button subtle full"
                    to={`/people/${data.subject_person_id}`}
                  >
                    بطاقة صاحب الترجمة
                    <ArrowLeft size={16} />
                  </Link>
                )}
              </section>
              <Notice>
                علامات الصفحات محفوظة من OpenITI. لا تمثل هنا توثيقًا محققًا
                لصفحات الطبعة.
              </Notice>
              {!section && (
                <button
                  className="button full subtle"
                  onClick={() => setShowSegments((v) => !v)}
                >
                  {showSegments ? "إخفاء المقاطع" : "استعراض المقاطع وحدودها"}
                </button>
              )}
            </aside>
          </div>
          {!section && <div className="reader-topics">
            <button
              className="button subtle"
              aria-expanded={showTopics}
              onClick={() => setTopicsPage(showTopics ? null : { id, page: 1 })}
            >
              {showTopics ? "إخفاء موضوعات الترجمة" : "استعراض موضوعات الترجمة"}
            </button>
            {showTopics && <LoadState {...pilotTopics} />}
            {showTopics && pilotTopics.data && <PilotTopicsPanel data={pilotTopics.data} biographyId={Number(id)} page={topicPage}
              setPage={page => setTopicsPage({ id, page })} />}
          </div>}
          {showSegments && (
            <section className="panel source-panel">
              <h2>المقاطع المستخرجة</h2>
              <LoadState {...segments} />
              {segments.data?.items.map((s) => (
                <div key={s.id} className="segment-row">
                  <span>
                    مقطع {number(s.id)} ·{" "}
                    <bdi>
                      [{s.source_char_start}, {s.source_char_end})
                    </bdi>
                  </span>
                  <Status value={s.segmentation_status} />
                  <Link
                    className="text-link"
                    to={`/reader/${id}?start=${s.source_char_start}&end=${s.source_char_end}`}
                  >
                    تظليل المقطع
                  </Link>
                  {session?.authenticated ? <button
                    className="button subtle"
                    onClick={() => setManual(s)}
                  >
                    ربط بموضوع
                  </button> : <Link className="text-link" to={`/login?next=${encodeURIComponent('/reader/' + id)}`}>دخول المدير لإضافة وسم</Link>}
                </div>
              ))}
              <Pagination
                data={segments.data}
                page={segmentPage}
                setPage={setSegmentPage}
              />
              {manual && (
                <ManualTag
                  key={manual.id}
                  segment={manual}
                  done={() => setManual(null)}
                />
              )}
              <Link to="/reviews?kind=segments" className="text-link">
                مراجعة حدود المقاطع
                <ArrowLeft size={16} />
              </Link>
            </section>
          )}
        </>
      )}
    </>
  );
}
