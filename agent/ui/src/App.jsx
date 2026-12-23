import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Avatar, Bar, BusyIndicator, Button, Dialog, FlexBox, Icon, Input, Label, MessageStrip, MultiComboBox, MultiComboBoxItem,
  ObjectStatus, Option, ProgressIndicator, RadioButton, Select, ShellBar, ShellBarItem, SideNavigation, SideNavigationItem,
  Text, TextArea, Title,
} from '@ui5/webcomponents-react';

const api = async (path, opts) => {
  const r = await fetch('api' + path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || r.statusText);
  return body;
};
const post = (path, json) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(json || {}) });
const num = (n) => (n ?? 0).toLocaleString();
const dur = (s) => (s == null || isNaN(s) ? '–' : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '–');
const initials = (name) => (name || '?').split(/[\s.@]+/).filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join('');
const STATUS = {
  done: { state: 'Positive', icon: 'sys-enter-2', text: 'Done' },
  error: { state: 'Negative', icon: 'error', text: 'Error' },
  running: { state: 'Information', icon: 'pending', text: 'Running' },
  'running / interrupted': { state: 'Critical', icon: 'alert', text: 'Not finished' },
  interrupted: { state: 'Critical', icon: 'alert', text: 'Interrupted' },
};
const Status = ({ s }) => { const m = STATUS[s] || { state: 'None', text: s }; return <ObjectStatus state={m.state} icon={m.icon && <Icon name={m.icon} />}>{m.text}</ObjectStatus>; };
const LEVEL_COLOR = { ERROR: 'var(--sapNegativeColor)', WARN: 'var(--sapCriticalColor)', INFO: 'var(--sapInformativeColor)' };

function Card({ title, sub, step, done, actions, children, style }) {
  return (
    <div className="card" style={style}>
      {(title || step) && (
        <div className="card-head">
          {step && <div className={'step-no' + (done ? ' done' : '')}>{done ? '✓' : step}</div>}
          <div style={{ flex: 1, minWidth: 0 }}>
            <h2>{title}</h2>
            {sub && <div className="sub">{sub}</div>}
          </div>
          {actions}
        </div>
      )}
      <div className="card-body">{children}</div>
    </div>
  );
}

function PageHead({ title, sub, children }) {
  return (
    <div className="page-head">
      <div><h1>{title}</h1>{sub && <p>{sub}</p>}</div>
      <FlexBox style={{ gap: '.5rem' }}>{children}</FlexBox>
    </div>
  );
}

function Slot({ slot, info, accept, onChange, setError, hint }) {
  const ref = useRef();
  const [busy, setBusy] = useState(false);
  const pick = async (e) => {
    setBusy(true);
    try {
      for (const f of e.target.files) {
        const fd = new FormData(); fd.append('file', f);
        const r = await fetch(`api/files/${slot}`, { method: 'POST', body: fd });
        if (!r.ok) throw new Error((await r.json()).detail || 'Upload failed');
      }
      onChange();
    } catch (err) { setError(err.message); } finally { setBusy(false); e.target.value = ''; }
  };
  const remove = async (name) => { try { await api(`/files/${slot}/${encodeURIComponent(name)}`, { method: 'DELETE' }); onChange(); } catch (err) { setError(err.message); } };
  const has = info.files.length > 0;
  return (
    <div style={{ padding: '.55rem 0', borderBottom: '1px solid var(--sapList_BorderColor, #eee)' }}>
      <FlexBox alignItems="Center" style={{ gap: '.75rem' }}>
        <input ref={ref} type="file" multiple={info.multiple} accept={accept} hidden onChange={pick} />
        <Icon name={has ? 'sys-enter-2' : 'document'} style={{ color: has ? 'var(--sapPositiveColor)' : 'var(--sapContent_IconColor)', flexShrink: 0 }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <Text style={{ fontWeight: 600 }}>{info.label}{info.mandatory ? ' *' : ''}</Text>
          {!has && <div className="muted">{hint || (info.multiple ? 'One or more files' : 'One file')}</div>}
          {info.files.map((f) => (
            <FlexBox key={f.name} alignItems="Center" style={{ gap: '.25rem' }}>
              <Text className="muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{f.name} · {Math.max(1, Math.round(f.size / 1024))} KB</Text>
              <Button design="Transparent" icon="decline" tooltip="Remove" onClick={() => remove(f.name)} />
            </FlexBox>
          ))}
        </div>
        {busy && <BusyIndicator active size="S" />}
        <Button design={has ? 'Transparent' : info.mandatory ? 'Emphasized' : 'Default'} icon="upload" onClick={() => ref.current.click()}>
          {has ? (info.multiple ? 'Add' : 'Replace') : 'Upload'}
        </Button>
      </FlexBox>
    </div>
  );
}

/* ------------------------------------------------------------------ Audit log page */
function AuditPage({ refreshKey }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState('');
  const [q, setQ] = useState('');
  const load = useCallback(() => api('/audit').then((d) => { setRows(d.rows); setErr(''); }).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load, refreshKey]);
  const all = rows || [];
  const shown = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? all.filter((r) => [r.user_name, r.user_email, r.model, r.status, r.scope_items, r.countries].join(' ').toLowerCase().includes(s)) : all;
  }, [all, q]);
  const tokens = all.reduce((a, r) => a + (r.total_tokens || 0), 0);
  const users = new Set(all.map((r) => r.user_email || r.user_name)).size;
  const finished = all.filter((r) => r.status !== 'running');
  const ok = finished.length ? Math.round((100 * finished.filter((r) => r.status === 'done').length) / finished.length) : null;
  return (
    <div className="page">
      <PageHead title="Audit log" sub="Every generation: who ran it, when, with which model and how many tokens.">
        <Button icon="refresh" onClick={load}>Refresh</Button>
        <Button icon="download" onClick={() => (window.location.href = 'api/audit.csv')}>Export CSV</Button>
      </PageHead>
      <div className="kpis">
        <div className="card kpi"><div className="label">Runs</div><div className="value">{num(all.length)}</div><div className="hint">all time</div></div>
        <div className="card kpi"><div className="label">Tokens used</div><div className="value">{num(tokens)}</div><div className="hint">input + output</div></div>
        <div className="card kpi"><div className="label">Users</div><div className="value">{num(users)}</div><div className="hint">distinct</div></div>
        <div className="card kpi"><div className="label">Success rate</div><div className="value">{ok == null ? '–' : `${ok}%`}</div><div className="hint">of finished runs</div></div>
      </div>
      <div className="card">
        <div className="toolbar">
          <Input icon={<Icon name="search" />} placeholder="Search user, model, status, scope item…" value={q} onInput={(e) => setQ(e.target.value)} style={{ width: 340 }} />
          <span className="muted">{shown.length} of {all.length} runs</span>
        </div>
        {err && <MessageStrip hideCloseButton design="Negative" style={{ margin: '1rem' }}>{err}</MessageStrip>}
        {rows == null && <div className="empty"><BusyIndicator active /></div>}
        {rows && all.length === 0 && <div className="empty"><Icon name="history" style={{ width: 40, height: 40 }} /><div>No runs yet.</div></div>}
        {shown.length > 0 && (
          <div className="tbl-wrap" style={{ maxHeight: 'calc(100vh - 22rem)' }}>
            <table className="tbl">
              <thead><tr>
                <th>Started</th><th>User</th><th>Status</th><th>Model</th><th className="num">Input</th><th className="num">Output</th><th className="num">Total tokens</th><th className="num">Calls</th><th>Duration</th><th>Scope items</th>
              </tr></thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.id} title={`${r.countries ? 'Countries: ' + r.countries + '\n' : ''}${r.output_file ? 'File: ' + r.output_file + '\n' : ''}${r.error ? 'Error: ' + r.error : ''}`}>
                    <td>{when(r.started_at)}</td>
                    <td><FlexBox alignItems="Center" style={{ gap: '.5rem' }}><Avatar size="XS" initials={initials(r.user_name)} /><span>{r.user_name}</span></FlexBox></td>
                    <td><Status s={r.status} /></td>
                    <td>{r.model || (r.used_llm ? '–' : 'template wording')}</td>
                    <td className="num">{num(r.input_tokens)}</td>
                    <td className="num">{num(r.output_tokens)}</td>
                    <td className="num" style={{ fontWeight: 600 }}>{num(r.total_tokens)}</td>
                    <td className="num">{num(r.llm_calls)}</td>
                    <td>{dur(r.duration_s)}</td>
                    <td style={{ maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis' }}>{r.scope_items || '–'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ Run logs page */
function LogsPage({ refreshKey }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [sel, setSel] = useState(null);
  const [lines, setLines] = useState(null);
  const [q, setQ] = useState('');
  const [level, setLevel] = useState('ALL');
  const load = useCallback(() => api('/logs/runs').then((d) => { setData(d); setErr(''); return d; }).catch((e) => setErr(e.message)), []);
  const open = useCallback((id) => { setSel(id); setLines(null); api(`/logs/runs/${id}`).then((d) => setLines(d.rows)).catch((e) => setErr(e.message)); }, []);
  useEffect(() => { load().then((d) => { if (d?.rows?.length && !sel) open(d.rows[0].run_id); }); }, [load, refreshKey]); // eslint-disable-line
  const runs = data?.rows || [];
  const shown = runs.filter((r) => { const s = q.trim().toLowerCase(); return !s || [r.user_id, r.start_msg, r.finish_msg, r.run_id].join(' ').toLowerCase().includes(s); });
  const run = runs.find((r) => r.run_id === sel);
  const visible = (lines || []).filter((l) => level === 'ALL' || l.level === level);
  const secs = run ? (new Date(run.last_ts) - new Date(run.started)) / 1000 : null;
  return (
    <div className="page">
      <PageHead title="Run logs" sub={data?.enabled === false ? 'Run logs are stored in SAP HANA Cloud and are available when the agent runs on Kyma.' : 'Step-by-step log of every run, stored in SAP HANA Cloud (AGENT_LOG_USER_STORY_AGENT).'}>
        <Button icon="refresh" onClick={() => { load(); if (sel) open(sel); }}>Refresh</Button>
      </PageHead>
      {err && <MessageStrip hideCloseButton design="Negative" style={{ marginBottom: '1rem' }}>{err}</MessageStrip>}
      <div className="md">
        <div className="card md-list">
          <div className="toolbar"><Input icon={<Icon name="search" />} placeholder="Search runs…" value={q} onInput={(e) => setQ(e.target.value)} style={{ width: '100%' }} /></div>
          <div className="items">
            {data == null && <div className="empty"><BusyIndicator active /></div>}
            {data && shown.length === 0 && <div className="empty"><Icon name="activity-items" style={{ width: 40, height: 40 }} /><div>{runs.length ? 'No run matches your search.' : 'No runs logged yet.'}</div></div>}
            {shown.map((r) => (
              <div key={r.run_id} className={'run-item' + (r.run_id === sel ? ' sel' : '')} onClick={() => open(r.run_id)}>
                <div className="top"><span className="when">{when(r.started)}</span><Status s={r.status} /></div>
                <div className="who">{r.user_id} · {r.lines} steps</div>
                <div className="res">{r.finish_msg || r.start_msg || '–'}</div>
              </div>
            ))}
          </div>
        </div>
        <div className="card md-detail">
          {!run && <div className="empty" style={{ flex: 1 }}><Icon name="activity-items" style={{ width: 48, height: 48 }} /><div>Select a run to see its steps.</div></div>}
          {run && (
            <>
              <div className="card-head" style={{ paddingBottom: '.75rem' }}>
                <div style={{ flex: 1 }}><h2>Run of {when(run.started)}</h2><div className="sub">{run.finish_msg || run.start_msg}</div></div>
                <Status s={run.status} />
              </div>
              <div className="facts">
                <div><div className="k">User</div><div className="v">{run.user_id}</div></div>
                <div><div className="k">Started</div><div className="v">{when(run.started)}</div></div>
                <div><div className="k">Duration</div><div className="v">{dur(secs)}</div></div>
                <div><div className="k">Steps</div><div className="v">{run.lines}</div></div>
                <div style={{ gridColumn: 'span 2' }}><div className="k">Run ID (also in AGENT_AUDIT_LOG)</div><div className="v" style={{ fontWeight: 400, fontFamily: 'monospace' }}>{run.run_id}</div></div>
              </div>
              <div className="toolbar">
                <Label>Level</Label>
                {['ALL', 'INFO', 'WARN', 'ERROR'].map((l) => (
                  <Button key={l} design={level === l ? 'Emphasized' : 'Transparent'} onClick={() => setLevel(l)}>{l === 'ALL' ? 'All' : l}</Button>
                ))}
              </div>
              <div className="scroll">
                {!lines && <div className="empty"><BusyIndicator active /></div>}
                {lines && visible.length === 0 && <div className="empty">No {level} entries in this run.</div>}
                {lines && visible.length > 0 && (
                  <div className="timeline">
                    {visible.map((l) => (
                      <div key={l.id} className="tl">
                        <span className="dot" style={{ background: LEVEL_COLOR[l.level] || 'var(--sapNeutralColor)' }} />
                        <div className="meta">
                          <span>{new Date(l.ts).toLocaleTimeString()}</span>
                          <span style={{ color: LEVEL_COLOR[l.level], fontWeight: 600 }}>{l.level}</span>
                          <span>·</span><span>{l.step}</span>
                        </div>
                        <div className="msg">{l.message}</div>
                        {l.details && (
                          <details><summary className="muted" style={{ cursor: 'pointer' }}>Details</summary>
                            <pre>{(() => { try { return JSON.stringify(JSON.parse(l.details), null, 2); } catch { return l.details; } })()}</pre>
                          </details>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ Help */
function HelpDialog({ open, onClose }) {
  return (
    <Dialog open={open} onClose={onClose} headerText="How it works and how to get the best result"
      footer={<Bar endContent={<Button design="Emphasized" onClick={onClose}>Close</Button>} />} style={{ width: 'min(720px, 95vw)' }}>
      <div style={{ padding: '0.5rem 1rem', lineHeight: 1.5, fontSize: 'var(--sapFontSize)', color: 'var(--sapTextColor)' }}>
        <Title level="H5">What the agent does</Title>
        <Text>It turns your project material into sprint-ready L4 activities, user stories, tasks and sub-tasks, each traced back to a scope item and to the document it came from. The result is a new Excel file – in the sample layout or in your own template. Your existing files are never changed.</Text>
        <Title level="H5" style={{ marginTop: 16 }}>Steps</Title>
        <ol style={{ margin: '4px 0', paddingLeft: '1.2rem' }}>
          <li>Check the AI model (step 1). The strongest available model is selected by default.</li>
          <li>Upload your files. The <b>KDD register</b>, <b>L4 plan</b>, <b>BPD</b> and <b>product backlog</b> are required; the workshop notes, Gap / WRICEF list, traceability matrix and any other files are optional but improve the result.</li>
          <li>Check the detected <b>scope items</b> and <b>countries</b>. Remove the ones you don't want and add any that are missing.</li>
          <li>Choose the output (sample format or your own template) and press <b>Generate</b>. Then download the Excel file.</li>
          <li>See every run in <b>Audit log</b> and its steps in <b>Run logs</b>.</li>
        </ol>
        <Title level="H5" style={{ marginTop: 16 }}>What gives the best result</Title>
        <ul style={{ margin: '4px 0', paddingLeft: '1.2rem' }}>
          <li><b>More and better material.</b> Every file you add gives the model more real project detail to write from. Add workshop notes or minutes, the Gap / WRICEF list, BPDs, the product backlog and a traceability matrix.</li>
          <li><b>Specific, decided content.</b> Complete KDD entries with the decision and its rationale, and workshop notes that name the scope item, beat short headings or empty rows.</li>
          <li><b>Scope item IDs written out</b> (for example BD6, J45) in your files, so they are detected and each requirement lands on the right scope item.</li>
          <li><b>Name the countries</b> in your material. They drive the country-specific test steps and the Country column.</li>
          <li><b>Use the free-text box</b> for rules the files don't hold: naming conventions, priorities, sprint length, what to leave out.</li>
          <li><b>Use your own template when you have one.</b> The model reads its headers and dropdowns and fills them in; a clearly labelled template is mapped more reliably.</li>
          <li><b>Check the run notes.</b> After generating, they list what was unmapped, skipped or approximated.</li>
        </ul>
        <Title level="H5" style={{ marginTop: 16 }}>Good to know</Title>
        <ul style={{ margin: '4px 0', paddingLeft: '1.2rem' }}>
          <li>Files can be Word, PowerPoint, PDF, Excel, CSV or text.</li>
          <li>Without material the output is mostly standard SAP content. Requirements that don't match any scope item are grouped under an "unmapped" activity for you to place.</li>
          <li>The owner column is left blank. Review the generated stories before loading them into your tool – the model can make mistakes.</li>
          <li>Every launch starts blank. Nothing you entered is kept between sessions.</li>
        </ul>
      </div>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ Generate page */
function GeneratePage({ st, load, setError, setInfo }) {
  const [freeText, setFreeText] = useState(null);
  const timer = useRef();
  const save = (patch) => { clearTimeout(timer.current); timer.current = setTimeout(() => post('/config', patch).then(load), 400); };
  const { config, files, claude, models, extract, job, countries, detected } = st;
  const detIds = detected.items.map((d) => d.id), detCodes = detected.countries.map((d) => d.code);
  const byId = new Map(st.known_scope.map((o) => [o.id, o]));
  detected.items.forEach((d) => byId.set(d.id, { id: d.id, name: d.name || (byId.get(d.id) || {}).name || '' }));
  const scopeOptions = [...byId.values()].sort((x, y) => x.id.localeCompare(y.id));
  const fTxt = freeText ?? config.free_text;
  const ex = extract.status || {}, meta = extract.meta;
  const exBusy = ['waiting_login', 'fetching', 'downloading'].includes(ex.state) && extract.running;
  const run = async (fn) => { setError(''); setInfo(''); try { await fn(); await load(); } catch (e) { setError(e.message); } };

  const slotKeys = Object.keys(files).filter((k) => k !== 'template');
  const mandatory = slotKeys.filter((k) => files[k].mandatory), optional = slotKeys.filter((k) => !files[k].mandatory);
  const checks = [
    { label: 'AI model available', ok: claude.loggedIn },
    ...mandatory.map((k) => ({ label: files[k].label, ok: files[k].files.length > 0 })),
    { label: `Scope items (${st.scope_ids.length})`, ok: st.scope_ids.length > 0 },
    { label: `Countries (${st.country_ids.length})`, ok: st.country_ids.length > 0 },
    ...(config.output_mode === 'template' ? [{ label: 'Output template', ok: files.template.files.length > 0 }] : []),
  ];
  const missing = checks.filter((c) => !c.ok && c.label !== 'AI model available').map((c) => c.label);
  const filesDone = mandatory.every((k) => files[k].files.length > 0);
  const scopeDone = st.scope_ids.length > 0 && st.country_ids.length > 0;
  const outDone = config.output_mode === 'default' || files.template.files.length > 0;

  return (
    <div className="page">
      <PageHead title="Generate L4 plan and user stories" sub="Upload your project material, check the scope and create a new Excel file. Existing files are never changed." />
      <div className="gen-grid">
        <div className="steps">
          <Card step="1" done={claude.loggedIn} title="AI model" sub="Story wording and reading of your attachments">
            <MessageStrip hideCloseButton design={claude.loggedIn ? 'Positive' : 'Critical'}>{claude.detail}</MessageStrip>
            {!claude.loggedIn && (
              <FlexBox style={{ gap: '.5rem', marginTop: 8 }}>
                <Button design="Emphasized" onClick={() => run(async () => setInfo((await post('/claude/login')).message))}>Sign in</Button>
                <Button onClick={() => run(() => api('/claude/status'))}>Check again</Button>
              </FlexBox>
            )}
            {claude.loggedIn && (
              <FlexBox alignItems="Center" style={{ gap: '1rem', marginTop: 10 }} wrap="Wrap">
                <Label showColon>Model</Label>
                {models.list.length === 0 ? <Text className="muted">Loading the available models…</Text> : (
                  <Select style={{ width: 460, maxWidth: '100%' }} onChange={(e) => post('/config', { model: e.detail.selectedOption.dataset.value }).then(load)}>
                    {models.list.map((m) => (
                      <Option key={m.value} data-value={m.value} selected={(config.model || models.best || 'default') === m.value}>
                        {m.label}{m.value === models.best && !config.model ? ' – strongest (default)' : ''}
                      </Option>
                    ))}
                  </Select>
                )}
              </FlexBox>
            )}
          </Card>

          <Card step="2" done={filesDone} title="Project material" sub="Required files – * = mandatory">
            {mandatory.map((k) => <Slot key={k} slot={k} info={files[k]} onChange={load} setError={setError}
              accept={k === 'l4' ? '.xlsx,.xlsm' : undefined} hint={k === 'l4' ? 'Excel (the L4 plan format)' : undefined} />)}
          </Card>

          <Card step="3" done={scopeDone} title="Scope items and countries" sub="Detected from your files – remove what you don't need, search to add more">
            <Label showColon>Scope items</Label>
            <MultiComboBox style={{ width: '100%' }} placeholder={detected.loading ? 'Detecting scope items in your files…' : 'Type an ID or name to add'}
              onSelectionChange={(e) => {
                const sel = e.detail.items.map((i) => i.dataset.id);
                post('/config', { scope_excluded: detIds.filter((x) => !sel.includes(x)), scope_added: sel.filter((x) => !detIds.includes(x)) }).then(load);
              }}>
              {scopeOptions.map((o) => <MultiComboBoxItem key={o.id} data-id={o.id} text={o.name ? `${o.id} – ${o.name}` : o.id} selected={st.scope_ids.includes(o.id)} />)}
            </MultiComboBox>
            <div className="muted" style={{ margin: '4px 0 12px' }}>{detected.loading ? 'Detecting…' : `${detIds.length} detected · ${st.scope_ids.length} selected`}</div>
            <Label showColon>Countries</Label>
            <MultiComboBox style={{ width: '100%' }} placeholder={detected.loading ? 'Detecting countries in your files…' : 'Type a code or name to add'}
              onSelectionChange={(e) => {
                const sel = e.detail.items.map((i) => i.dataset.code);
                post('/config', { country_excluded: detCodes.filter((x) => !sel.includes(x)), country_added: sel.filter((x) => !detCodes.includes(x)) }).then(load);
              }}>
              {countries.map((c) => <MultiComboBoxItem key={c.code} data-code={c.code} text={`${c.code} – ${c.name}`} selected={st.country_ids.includes(c.code)} />)}
            </MultiComboBox>
            <div className="muted" style={{ marginTop: 4 }}>{detected.loading ? 'Detecting…' : `${detCodes.length} detected · ${st.country_ids.length} selected`}</div>
          </Card>

          <Card step="4" title="More material (optional)" sub="Every extra file gives the model more real project detail">
            {optional.map((k) => <Slot key={k} slot={k} info={files[k]} onChange={load} setError={setError} />)}
            <div style={{ height: 12 }} />
            <Label showColon>Anything else the agent should know</Label>
            <TextArea rows={3} style={{ width: '100%' }} placeholder="Constraints, naming rules, priorities, sprint length, what to leave out…"
              value={fTxt} onInput={(e) => { setFreeText(e.target.value); save({ free_text: e.target.value }); }} />
          </Card>

          <Card step="5" done={outDone} title="Output format" sub="A new Excel file is always created">
            <FlexBox direction="Column" style={{ gap: '.25rem' }}>
              <RadioButton name="out" text="Sample format (L4 Activity › User Story › Task › Sub-task)" checked={config.output_mode === 'default'}
                onChange={() => post('/config', { output_mode: 'default' }).then(load)} />
              <div className="muted" style={{ marginLeft: '2rem' }}><a href="api/template/sample">Download the sample</a></div>
              <RadioButton name="out" text="My own template (Cloud ALM, ADO, Jira, any Excel)" checked={config.output_mode === 'template'}
                onChange={() => post('/config', { output_mode: 'template' }).then(load)} />
            </FlexBox>
            {config.output_mode === 'template' && (
              <div style={{ marginLeft: '2rem', marginTop: 6 }}>
                <Slot slot="template" info={{ ...files.template, mandatory: true }} onChange={load} setError={setError} accept=".xlsx,.xlsm" hint="Excel template – the model works out which column gets what" />
              </div>
            )}
          </Card>

          {!extract.disabled && (
            <Card title="SAP Process Navigator data" sub="Reference data reused for every run"
              actions={<Button icon="refresh" disabled={exBusy} onClick={() => run(async () => {
                await post('/extract/refresh');
                setInfo('An Edge window opens – sign in to SAP there and leave it open until the status shows Done.');
              })}>Refresh</Button>}>
              <Text className="muted">{meta ? <>Last refreshed: <b>{new Date(meta.last_refreshed).toLocaleString()}</b></> : 'Last refreshed: never'}</Text>
              {ex.state && ex.state !== 'never' && ex.state !== 'done' && (
                <div style={{ marginTop: 8 }}>
                  <MessageStrip hideCloseButton design={ex.state === 'error' ? 'Negative' : 'Information'}>{ex.message}</MessageStrip>
                  {exBusy && ex.total > 0 && <ProgressIndicator value={Math.round((100 * ex.done) / ex.total)} style={{ marginTop: 8 }} />}
                </div>
              )}
            </Card>
          )}
        </div>

        <div className="gen-side">
          <Card title="Run" sub={job.state === 'running' ? 'Generating…' : missing.length ? `${missing.length} item(s) still needed` : 'Ready to generate'}>
            <ul className="checklist">
              {checks.map((c) => (
                <li key={c.label}>
                  <Icon name={c.ok ? 'sys-enter-2' : 'circle-task'} style={{ color: c.ok ? 'var(--sapPositiveColor)' : 'var(--sapContent_IconColor)', width: 16, height: 16 }} />
                  <span style={{ color: c.ok ? 'var(--sapTextColor)' : 'var(--sapContent_LabelColor)' }}>{c.label}</span>
                </li>
              ))}
            </ul>
            <Button design="Emphasized" icon="play" style={{ width: '100%' }} disabled={missing.length > 0 || job.state === 'running' || exBusy}
              onClick={() => run(() => post('/generate'))}>Generate</Button>
            {job.state === 'running' && (
              <FlexBox alignItems="Center" style={{ gap: 8, marginTop: 12 }}><BusyIndicator active size="S" /><Text>{job.message}</Text></FlexBox>
            )}
            {job.state === 'error' && <MessageStrip hideCloseButton design="Negative" style={{ marginTop: 12 }}>{job.message}</MessageStrip>}
          </Card>

          {job.state === 'done' && job.result && (
            <Card title="Result" sub={job.result.mode === 'template' ? 'Written into your template' : 'Sample format'}>
              <div className="kpis" style={{ gridTemplateColumns: 'repeat(3, 1fr)', gap: '.5rem', marginBottom: '.75rem' }}>
                <div><div className="muted">Stories</div><div style={{ fontSize: '1.4rem', fontWeight: 700 }}>{num(job.result.stories)}</div></div>
                <div><div className="muted">Scope items</div><div style={{ fontSize: '1.4rem', fontWeight: 700 }}>{num(job.result.scope_items)}</div></div>
                <div><div className="muted">Rows</div><div style={{ fontSize: '1.4rem', fontWeight: 700 }}>{num(job.result.rows)}</div></div>
              </div>
              <Button icon="excel-attachment" design="Emphasized" style={{ width: '100%' }} onClick={() => (window.location.href = `api/download/${job.result.file}`)}>Download Excel</Button>
              <div className="muted" style={{ marginTop: 6, wordBreak: 'break-all' }}>{job.result.file}{job.result.used_llm ? '' : ' · template wording'}</div>
              {job.result.log?.length > 0 && (
                <details style={{ marginTop: 10 }}><summary className="muted" style={{ cursor: 'pointer' }}>{job.result.log.length} run notes</summary>
                  <ul style={{ paddingLeft: '1.1rem', fontSize: '.8125rem' }}>{job.result.log.map((n, i) => <li key={i}>{n}</li>)}</ul></details>
              )}
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ Shell */
const PAGES = [
  { key: 'generate', text: 'Generate', icon: 'create' },
  { key: 'audit', text: 'Audit log', icon: 'history' },
  { key: 'logs', text: 'Run logs', icon: 'activity-items' },
];

export default function App() {
  const [st, setSt] = useState(null);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [help, setHelp] = useState(false);
  const fromHash = () => { const h = window.location.hash.slice(1); return PAGES.some((p) => p.key === h) ? h : null; };
  const [page, setPage] = useState(() => { try { return fromHash() || localStorage.getItem('usa.page') || 'generate'; } catch { return fromHash() || 'generate'; } });
  useEffect(() => { const f = () => { const h = fromHash(); if (h) setPage(h); }; window.addEventListener('hashchange', f); return () => window.removeEventListener('hashchange', f); }, []); // eslint-disable-line
  const [collapsed, setCollapsed] = useState(false);
  const [me, setMe] = useState(null);

  const load = useCallback(() => api('/state').then(setSt).catch((e) => setError('Backend not reachable: ' + e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 2000); return () => clearInterval(t); }, [load]);
  useEffect(() => { api('/me').then(setMe).catch(() => {}); }, []);
  const go = (k) => { setPage(k); window.history.replaceState(null, '', '#' + k); try { localStorage.setItem('usa.page', k); } catch { /* ignore */ } };
  const running = st?.job?.state === 'running';

  return (
    <div className="shell">
      <ShellBar
        primaryTitle="User Story Agent"
        secondaryTitle="SAP S/4HANA Public Cloud"
        startButton={<Button icon="menu2" design="Transparent" tooltip="Collapse or expand the side panel" onClick={() => setCollapsed((c) => !c)} />}
        profile={<Avatar initials={initials(me?.name)} />}
        onProfileClick={() => {}}
      >
        <ShellBarItem icon="hint" text="How it works" onClick={() => setHelp(true)} />
      </ShellBar>
      <HelpDialog open={help} onClose={() => setHelp(false)} />
      <div className="shell-body">
        <SideNavigation className="shell-nav" collapsed={collapsed} onSelectionChange={(e) => go(e.detail.item.dataset.key)}
          fixedItems={<SideNavigationItem text="How it works" icon="hint" unselectable onClick={() => setHelp(true)} />}>
          {PAGES.map((p) => (
            <SideNavigationItem key={p.key} data-key={p.key} text={p.key === 'generate' && running ? 'Generate (running…)' : p.text} icon={p.icon} selected={page === p.key} />
          ))}
        </SideNavigation>
        <main className="shell-main">
          {(error || info) && (
            <div style={{ padding: '1rem 1.5rem 0', maxWidth: 1400, margin: '0 auto' }}>
              {error && <MessageStrip design="Negative" onClose={() => setError('')}>{error}</MessageStrip>}
              {info && <MessageStrip design="Information" onClose={() => setInfo('')} style={{ marginTop: error ? 8 : 0 }}>{info}</MessageStrip>}
            </div>
          )}
          {!st && <div className="empty" style={{ paddingTop: '6rem' }}><BusyIndicator active /></div>}
          {st && page === 'generate' && <GeneratePage st={st} load={load} setError={setError} setInfo={setInfo} />}
          {st && page === 'audit' && <AuditPage refreshKey={st.job.state} />}
          {st && page === 'logs' && <LogsPage refreshKey={st.job.state} />}
        </main>
      </div>
    </div>
  );
}
