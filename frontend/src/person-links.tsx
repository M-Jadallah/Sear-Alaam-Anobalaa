import { useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { number, params, postReview, useApi } from "./api";
import type { List, Row } from "./api";
import { useAuth } from "./auth";
import { LoadState, Status, readerLink } from "./components";

export function PersonAliases({
  person,
  aliases,
  biographies,
  onChanged,
}: {
  person: Row;
  aliases: Row[];
  biographies: Row[];
  onChanged: () => void;
}) {
  const { session } = useAuth();
  const [alias, setAlias] = useState("");
  const [biography, setBiography] = useState(biographies[0]?.id ? String(biographies[0].id) : "");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const production = session?.mode === "production";
  const actor = production ? session.username ?? "" : reviewer.trim();
  const range = Boolean(biography && start && end && Number(end) > Number(start) && Number(end) - Number(start) <= 2000);
  const preview = useApi<Row>(range && person.source_id
    ? `/api/sources/${person.source_id}/text?${params({ start, end })}`
    : null);

  async function saveAlias(
    aliasValue: string,
    status: "reviewed" | "rejected" | "candidate",
    evidenceBioId?: number,
    withRange = false,
    event?: FormEvent,
  ) {
    event?.preventDefault();
    setSaving(true);
    setError("");
    try {
      await postReview(`/api/people/${person.id}/aliases`, {
        alias: aliasValue.trim(),
        review_status: status,
        reviewer: actor,
        note: note.trim(),
        ...(evidenceBioId ? { evidence_biography_id: evidenceBioId } : {}),
        ...(withRange && range ? { source_char_start: Number(start), source_char_end: Number(end) } : {}),
      });
      setAlias("");
      setStart("");
      setEnd("");
      setNote("");
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (!aliases.length && !session?.authenticated) return null;
  return <section className="panel source-panel">
    <h2>الصيغ والكنى المفهرسة</h2>
    {aliases.length > 0 ? (
      <div className="directory">
        {aliases.map(item => (
          <div key={item.id} className="segment-row">
            <div>
              <strong>{item.alias}</strong>{" "}
              <Status value={item.review_status} />
              {item.evidence_biography_id && (
                <>
                  {" · "}
                  <Link className="text-link" to={`/reader/${item.evidence_biography_id}`}>
                    {item.evidence_biography_ordinal
                      ? `ترجمة ${number(item.evidence_biography_ordinal)}`
                      : `ترجمة ${number(item.evidence_biography_id)}`}
                  </Link>
                </>
              )}
            </div>
            {session?.authenticated && (
              <div className="actions">
                {item.review_status !== "reviewed" && (
                  <button
                    type="button"
                    className="button subtle"
                    disabled={saving || !actor || !note.trim()}
                    onClick={() => void saveAlias(item.alias ?? "", "reviewed", item.evidence_biography_id)}
                  >
                    اعتماد الصيغة
                  </button>
                )}
                {item.review_status !== "rejected" && (
                  <button
                    type="button"
                    className="button reject"
                    disabled={saving || !actor || !note.trim()}
                    onClick={() => void saveAlias(item.alias ?? "", "rejected", item.evidence_biography_id)}
                  >
                    التراجع عن الصيغة
                  </button>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    ) : (
      <p className="muted small">لا توجد صيغ مضافة لهذه الهوية.</p>
    )}
    {session?.authenticated && (
      <details>
        <summary>إضافة أو مراجعة صيغة اسم</summary>
        <p className="small">سجّل اسم المراجع وسبب القرار قبل اعتماد صيغة أو التراجع عنها. يمكن ربط الصيغة بنطاق شاهد حرفي داخل الترجمة.</p>
        <form onSubmit={event => void saveAlias(alias, "reviewed", biography ? Number(biography) : undefined, true, event)}>
          <div className="form-grid">
            <label>الصيغة أو الكنية<input value={alias} onChange={event => setAlias(event.target.value)} maxLength={200} /></label>
            <label>معرّف ترجمة الشاهد<input type="number" min={1} value={biography} onChange={event => setBiography(event.target.value)} /></label>
            <label>بداية الشاهد (اختياري)<input type="number" min={0} value={start} onChange={event => setStart(event.target.value)} /></label>
            <label>نهاية الشاهد (اختياري)<input type="number" min={1} value={end} onChange={event => setEnd(event.target.value)} /></label>
            <label>اسم المراجع<input readOnly={production} value={production ? actor : reviewer} onChange={event => setReviewer(event.target.value)} maxLength={100} /></label>
            <label>سبب القرار<input value={note} onChange={event => setNote(event.target.value)} maxLength={3000} /></label>
          </div>
          <LoadState {...preview} />
          {preview.data?.text_original && <pre className="quote">{preview.data.text_original}</pre>}
          <button className="primary" type="submit" disabled={saving || !alias.trim() || !biography || !actor || !note.trim()}>اعتماد الصيغة</button>
        </form>
        {error && <p role="alert" className="form-error">{error}</p>}
      </details>
    )}
  </section>;
}

export function PersonLinks({ person }: { person: Row }) {
  const { session } = useAuth();
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [other, setOther] = useState(0);
  const [biography, setBiography] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const links = useApi<{ items: Row[] }>(`/api/people/${person.id}/identity-links`, revision);
  const matches = useApi<List>(submittedQuery ? `/api/people?${params({ q: submittedQuery })}` : null);
  const production = session?.mode === "production";
  const actor = production ? session.username ?? "" : reviewer.trim();
  const range = Boolean(biography && start && end && Number(end) > Number(start) && Number(end) - Number(start) <= 2000);
  const preview = useApi<Row>(range && person.source_id
    ? `/api/sources/${person.source_id}/text?${params({ start, end })}`
    : null);

  async function save(otherId: number, status: "reviewed" | "retracted", event?: FormEvent) {
    event?.preventDefault();
    setSaving(true);
    setError("");
    try {
      await postReview(`/api/people/${person.id}/identity-links`, {
        other_person_id: otherId,
        review_status: status,
        reviewer: actor,
        note: note.trim(),
        ...(status === "reviewed" && { biography_id: Number(biography), source_char_start: Number(start), source_char_end: Number(end) }),
      });
      setRevision(value => value + 1);
      setNote("");
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (!session?.authenticated && !links.data?.items.length) return null;
  return <section className="panel source-panel">
    <h2>صلات الهوية المراجَعة</h2>
    <LoadState {...links} />
    {links.data?.items.map(link => <div key={link.id} className="segment-row">
      <Link to={`/people/${link.person_id}`}>{link.display_name} · هوية {number(link.person_id)}</Link>
      <Link className="text-link" to={readerLink(link)}>اقرأ الشاهد</Link>
      {session?.authenticated && <button type="button" disabled={saving || !actor || !note.trim()}
        onClick={() => void save(link.person_id!, "retracted")}>التراجع عن الربط</button>}
    </div>)}
    {session?.authenticated && <details>
      <summary>مراجعة صلة هوية</summary>
      <p className="small">اختر الهوية المقابلة، وراجع شاهد الربط من النص. اذكر سبب القرار عند الربط أو التراجع.</p>
      <form className="filter-search" onSubmit={event => {
        event.preventDefault();
        setOther(0);
        setSubmittedQuery(query.trim());
      }}>
        <input aria-label="البحث عن الهوية المقابلة" value={query} onChange={event => setQuery(event.target.value)} maxLength={250} />
        <button type="submit">ابحث عن هوية</button>
      </form>
      <LoadState {...matches} />
      <form onSubmit={event => void save(other, "reviewed", event)}>
        <div className="form-grid">
          <label>الهوية المقابلة
            <select value={other} onChange={event => setOther(Number(event.target.value))}>
              <option value={0}>اختر هوية</option>
              {matches.data?.items.filter(row => row.id !== person.id && row.source_id === person.source_id).map(row => (
                <option key={row.id} value={row.id}>
                  {row.display_name ?? row.canonical_name}{row.biography_ordinal ? ` · ترجمة ${number(row.biography_ordinal)}` : ""} · هوية {number(row.id)}
                </option>
              ))}
            </select>
          </label>
          {(() => {
            const chosen = matches.data?.items.find(row => row.id === other);
            return chosen ? (
              <p className="small muted">
                الاسم الكامل: {chosen.canonical_name}{chosen.biography_heading ? ` · ${chosen.biography_heading}` : ""}
              </p>
            ) : null;
          })()}
          <label>معرّف ترجمة الشاهد<input type="number" min={1} value={biography} onChange={event => setBiography(event.target.value)} /></label>
          <label>بداية الشاهد<input type="number" min={0} value={start} onChange={event => setStart(event.target.value)} /></label>
          <label>نهاية الشاهد<input type="number" min={1} value={end} onChange={event => setEnd(event.target.value)} /></label>
          <label>اسم المراجع<input readOnly={production} value={production ? actor : reviewer} onChange={event => setReviewer(event.target.value)} maxLength={100} /></label>
          <label>سبب القرار<input value={note} onChange={event => setNote(event.target.value)} maxLength={3000} /></label>
        </div>
        <LoadState {...preview} />
        {preview.data?.text_original && <pre className="quote">{preview.data.text_original}</pre>}
        <button className="primary" type="submit" disabled={saving || !other || !preview.data?.text_original || !actor || !note.trim()}>اعتماد صلة الهوية</button>
      </form>
      {error && <p role="alert" className="form-error">{error}</p>}
    </details>}
  </section>;
}
