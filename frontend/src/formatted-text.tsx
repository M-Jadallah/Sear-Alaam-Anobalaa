import { Fragment, memo, useState } from "react";
import type { ReadingRun, ReadingView, Row } from "./api";

export function PageReference({ run, start, end }: { run: ReadingRun; start?: number; end?: number }) {
  const [open, setOpen] = useState(false);
  const selected = start !== undefined && end !== undefined && start >= run.source_char_start && end <= run.source_char_end;
  const Container = selected ? "mark" : "span";
  return (
    <Container className="page-anchor" data-source-start={run.source_char_start} data-source-end={run.source_char_end}>
      <button type="button" className="page-reference-button" aria-label={`إحالة ${run.text}`}
        aria-expanded={open} onClick={() => setOpen(value => !value)} onKeyDown={event => { if (event.key === "Escape") setOpen(false); }}>
        <bdi>{run.is_unknown ? "صفحة غير محددة" : run.text}</bdi>
      </button>
      {open && <span className="page-popover" role="note">
        <bdi>{run.raw_marker ?? run.text}</bdi>
        <br />
        {run.is_unknown ? "علامة صفرية؛ لا تعيّن صفحة." : "علامة OpenITI خام، غير محققة طباعيًا."}
      </span>}
    </Container>
  );
}

function Run({
  run,
  start,
  end,
}: {
  run: ReadingRun;
  start?: number;
  end?: number;
}) {
  if (run.type === "annotation") return null;
  if (run.type === "page") return <PageReference run={run} start={start} end={end} />;
  if (run.type === "virtual_space") return <Fragment>{run.text}</Fragment>;
  const a = run.source_char_start;
  const b = run.source_char_end;
  const selected =
    start !== undefined && end !== undefined && start < b && end > a;
  if (!selected)
    return (
      <span data-source-start={a} data-source-end={b}>
        {run.text}
      </span>
    );
  const chars = Array.from(run.text);
  const left = Math.max(0, start - a);
  const right = Math.min(chars.length, end - a);
  return (
    <span data-source-start={a} data-source-end={b}>
      {chars.slice(0, left).join("")}
      <mark data-source-start={a + left} data-source-end={a + right}>
        {chars.slice(left, right).join("")}
      </mark>
      {chars.slice(right).join("")}
    </span>
  );
}

export const FormattedText = memo(function FormattedText({
  view,
  start,
  end,
  className = "",
}: {
  view: Pick<ReadingView, "blocks">;
  start?: number;
  end?: number;
  className?: string;
}) {
  return (
    <div className={`formatted-text ${className}`} data-testid="formatted-text">
      {view.blocks.map((block) => {
        const children = block.runs.map((run, i) => (
          <Run
            key={`${i}-${run.source_char_start}`}
            run={run}
            start={start}
            end={end}
          />
        ));
        const props = {
          "data-source-start": block.source_char_start,
          "data-source-end": block.source_char_end,
        };
        return block.type === "heading" ? (
          <h2
            key={block.id}
            {...props}
            className={`reading-heading level-${block.level ?? 1}`}
          >
            {children}
          </h2>
        ) : (
          <p key={block.id} {...props}>
            {children}
          </p>
        );
      })}
    </div>
  );
});

export function citationFor(reference: Partial<Row> = {}) {
  const first = reference.first_page_marker ?? reference.page_marker;
  const last = reference.last_page_marker;
  const sha = reference.source_sha256 ?? reference.source?.sha256;
  return [
    `المصدر ${reference.source_id ?? "غير محدد"}`,
    sha && `SHA-256 ${sha}`,
    reference.source_ordinal && `ترتيب الترجمة ${reference.source_ordinal}`,
    `النطاق [${reference.source_char_start ?? "?"}, ${reference.source_char_end ?? "?"})`,
    first && last && (reference.page_marker_crossed || first !== last)
      ? `${first} إلى ${last} (علامتا OpenITI غير محققتين طباعيًا)`
      : (first ?? last) && `${first ?? last} (علامة OpenITI غير محققة طباعيًا)`,
  ].filter(Boolean).join(" · ");
}
