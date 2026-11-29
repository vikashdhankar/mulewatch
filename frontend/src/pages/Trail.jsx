import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, can, caseId, istTime } from "../api";
import { useAuth } from "../auth";
import { Empty, Icon, RiskBadge } from "../components/ui";
import { useT } from "../i18n";

const KINDS = [["", "All"], ["phone", "Phone"], ["upi", "UPI ID"], ["bank_account", "Bank account"], ["ifsc", "IFSC"],
  ["crypto_wallet", "Crypto wallet"], ["telegram", "Telegram account"]];
const KIND_LABEL = Object.fromEntries(KINDS);
const CAT_LABEL = { payout_mule: "Payout Mule", account_sale: "Account Sale", usdt_p2p: "USDT P2P",
  crypto_investment_scam: "Crypto Investment Scam", task_job_scam: "Task/Job Scam", legit_finance: "Legit Finance", unrelated: "Unrelated" };

function Detail({ id }) {
  const { t } = useT();
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => { setD(null); api.trailItem(id).then(setD).catch((e) => setErr(e.message)); }, [id]);
  if (err) return <p className="muted">{err}</p>;
  if (!d) return <p className="muted">{t("Loading…")}</p>;
  return (
    <div className="trail-detail">
      <h3>{t("Cases")}</h3>
      <div className="tbl-wrap"><table className="tbl tbl-tight">
        <thead><tr><th>{t("Case")}</th><th>{t("Risk")}</th><th>{t("Source")}</th><th>{t("Posted by")}</th><th>{t("Category")}</th><th>{t("Status")}</th></tr></thead>
        <tbody>{d.cases.map((c) => (
          <tr key={c.id}><td><Link to={`/case/${c.id}`}>{caseId(c.id)}</Link></td><td><RiskBadge level={c.level} score={c.score} /></td>
            <td>{t(c.platform)}</td><td>{c.author}</td><td>{t(c.category)}</td><td>{t(c.status)}</td></tr>
        ))}</tbody>
      </table></div>
      {d.telegram_posts.length > 0 && <>
        <h3>{t("Seen in Telegram posts")}</h3>
        <p className="muted small">{t("Includes low-risk posts that did not become a case. Post text is shown masked.")}</p>
        <div className="tbl-wrap"><table className="tbl tbl-tight">
          <thead><tr><th>{t("Posted (IST)")}</th><th>{t("Channel")}</th><th>{t("Route")}</th><th>{t("Post")}</th></tr></thead>
          <tbody>{d.telegram_posts.map((p, i) => (
            <tr key={i}><td className="nowrap">{istTime(p.posted_at)}</td><td>@{p.channel}</td>
              <td>{p.case_id ? <Link to={`/case/${p.case_id}`}>{caseId(p.case_id)}</Link> : <span className="muted">{t("stored only")}</span>}
                <div className="muted small">{t(p.route)} · {Math.round(p.score)} · {t(CAT_LABEL[p.category] || p.category)}</div></td>
              <td className="small">{p.text} {p.link && <a href={p.link} target="_blank" rel="noreferrer"><Icon name="link" size={14} /></a>}</td></tr>
          ))}</tbody>
        </table></div>
      </>}
    </div>
  );
}

export default function Trail() {
  const { t } = useT();
  const { me } = useAuth();
  const [kind, setKind] = useState("");
  const [linked, setLinked] = useState(true);
  const [q, setQ] = useState("");
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);
  const [msg, setMsg] = useState("");
  const params = { kind, linked, q };

  useEffect(() => {
    const h = setTimeout(() => api.trail(params).then(setData).catch((e) => setMsg(e.message)), q ? 300 : 0);
    return () => clearTimeout(h);
  }, [kind, linked, q]); // eslint-disable-line react-hooks/exhaustive-deps

  const exportCsv = async () => {
    setMsg("");
    try { const r = await api.trailCsv(params); setMsg(t("Saved {name}. The export is recorded in the audit log.", { name: r.name })); }
    catch (e) { setMsg(e.message); }
  };

  return (
    <div>
      <div className="page-head">
        <h1>{t("Money trail")}</h1>
        <p>{t("Phone numbers, UPI IDs, bank accounts, IFSC codes, crypto wallets and Telegram accounts from cases, linked across cases, sources and watched Telegram channels. An identifier that turns up in several places is a lead: send the list to the bank, NPCI or I4C.")}</p>
      </div>
      <section className="panel">
        <div className="filters">
          <div className="seg">{KINDS.map(([k, label]) => (
            <button key={k} className={`seg-btn${kind === k ? " on-indigo" : ""}`} onClick={() => setKind(k)}>
              {t(label)}{data && k && data.counts[k] ? ` (${data.counts[k]})` : ""}</button>
          ))}</div>
          <label className="check-row"><input type="checkbox" checked={linked} onChange={(e) => setLinked(e.target.checked)} /> {t("Only identifiers seen in 2 or more places")}</label>
          <input className="trail-search" placeholder={t("Search a number, UPI ID, bank or case")} value={q} onChange={(e) => setQ(e.target.value)} />
          {can(me, "IO") && <button className="btn btn-sm" onClick={exportCsv}><Icon name="download" size={16} /> {t("Export for bank / I4C (CSV)")}</button>}
        </div>
        {msg && <p className="muted small">{msg}</p>}
        {data && <p className="muted small">
          {t("{n} identifiers shown; {l} of all identifiers appear in 2 or more places (cases or channels).", { n: data.total, l: data.linked_total })}
          {data.telegram_linking
            ? " " + t("{n} more identifiers were seen only in low-risk Telegram posts; the watcher keeps only their keyed hash, not the value.", { n: data.telegram_only_identifiers })
            : " " + t("Telegram linking is off on this server (the watcher's hash key is not set).")}
          {!can(me, "IO") && " " + t("Numbers are partly hidden for analysts.")}
        </p>}
        {!data ? <p className="muted">{t("Loading…")}</p> : data.items.length === 0 ? (
          <Empty title={t("No identifiers here yet")}>{t("They appear when cases at Medium or above contain phone numbers, UPI IDs, accounts or wallets.")}</Empty>
        ) : (
          <div className="tbl-wrap"><table className="tbl tbl-tight trail-tbl">
            <thead><tr><th>{t("Identifier")}</th><th>{t("Bank / app")}</th><th>{t("Cases")}</th><th>{t("Telegram channels")}</th><th>{t("Sources")}</th><th>{t("Highest risk")}</th><th>{t("Last seen")}</th></tr></thead>
            <tbody>{data.items.map((r) => (
              <FragmentRow key={r.id} r={r} open={open === r.id} onToggle={() => setOpen(open === r.id ? null : r.id)} />
            ))}</tbody>
          </table></div>
        )}
      </section>
    </div>
  );
}

function FragmentRow({ r, open, onToggle }) {
  const { t } = useT();
  return (
    <>
      <tr className={`clickable${open ? " open" : ""}`} onClick={onToggle}>
        <td><span className="chip">{t(KIND_LABEL[r.kind] || r.label)}</span> <code>{r.value}</code>
          {r.places >= 2 && <span className="chip chip-ring">{t("{n} places", { n: r.places })}</span>}</td>
        <td>{r.bank || <span className="muted">–</span>}{r.detail && <div className="muted small">{r.detail}</div>}</td>
        <td>{r.cases.slice(0, 4).map((c) => <Link key={c.id} to={`/case/${c.id}`} onClick={(e) => e.stopPropagation()} className="case-link">{caseId(c.id)}</Link>)}
          {r.case_count > 4 && <span className="muted small"> +{r.case_count - 4}</span>}</td>
        <td>{r.tg_channels.length ? <>{r.tg_channels.slice(0, 3).map((c) => <div key={c} className="small">@{c}</div>)}
          {r.tg_channels.length > 3 && <span className="muted small">+{r.tg_channels.length - 3}</span>}
          <div className="muted small">{t("{n} posts", { n: r.tg_posts })}</div></> : <span className="muted">–</span>}</td>
        <td className="small">{r.sources.map((s) => t(s)).join(", ")}</td>
        <td>{r.max_score}</td>
        <td className="nowrap small">{istTime(r.last_seen)}</td>
      </tr>
      {open && <tr className="detail-row"><td colSpan={7}><Detail id={r.id} /></td></tr>}
    </>
  );
}
