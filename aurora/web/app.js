const SB_KEY = window.AURORA_SB_KEY || 'aurora_web_sidebar';
const $ = id => document.getElementById(id);
new ResizeObserver(() => document.documentElement.style.setProperty('--hh', document.querySelector('header').offsetHeight + 'px')).observe(document.querySelector('header'));
const log = $('log');
let lastId = 0, cur = null, curThink = null, tools = [], pendingApproval = null;   // tools: calls still waiting for a result
let thinkT0 = 0, thinkSeen = 0, thinkTimer = 0;   // server time of the first think chunk / local arrival (live counter)
const secs = s => s < 60 ? Math.max(1, Math.round(s)) + 's' : Math.floor(s / 60) + 'm ' + Math.round(s % 60) + 's';
// What Aurora is doing right now, shown under the log and in the status tag, so a hidden tool call or a long think never looks like a hang.
let liveLabel = '', liveSince = 0, liveTimer = 0, liveOpen = false, thinkText = '', turnTools = [];   // this turn's thinking and tool lines, for the tap-to-expand panel
function paintThink() {
  const pre = $('live-think'); pre.hidden = !liveOpen; $('live-line').setAttribute('aria-expanded', String(liveOpen));
  if (!liveOpen) return;
  const parts = [];
  if (thinkText) parts.push('THINKING\n' + thinkText);
  if (turnTools.length) parts.push('COMMANDS\n' + turnTools.join('\n'));
  pre.textContent = parts.join('\n\n') || 'Nothing yet.'; pre.scrollTop = pre.scrollHeight;
}
let thinkRaf = 0;   // R683: many chunks in one frame redraw the panel once
function paintThinkSoon() { if (!thinkRaf) thinkRaf = requestAnimationFrame(() => { thinkRaf = 0; paintThink(); }); }
function toggleLive() { if ($('live').hidden) return; liveOpen = !liveOpen; paintThink(); if (liveOpen) $('live').scrollIntoView({ block: 'nearest' }); }
const statusTap = () => { if ($('live').hidden) post('/api/wake', {}); else toggleLive(); };   // R426: "idle" wakes a sleeping model
$('live-line').onclick = toggleLive; $('status').onclick = statusTap;
for (const [e, f] of [[$('live-line'), toggleLive], [$('status'), statusTap]]) e.onkeydown = ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); f(); } };
$('status').setAttribute('role', 'button'); $('status').tabIndex = 0;
function paintLive() {
  const t = liveLabel + ' ' + secs((Date.now() - liveSince) / 1000);   // the counter runs for every state, so a long silent wait (a big prompt being read) never looks frozen
  $('live-line').textContent = t; $('status').textContent = t;
}
function live(txt) {
  if (!txt) { clearInterval(liveTimer); liveLabel = ''; $('live').hidden = true; return; }
  $('live').hidden = false; $('status').classList.add('busy');
  if (txt !== liveLabel) { liveLabel = txt; liveSince = Date.now(); }
  clearInterval(liveTimer); liveTimer = setInterval(paintLive, 1000); paintLive();
}
function endThink(t) {
  if (!curThink) return;
  clearInterval(thinkTimer);
  curThink.querySelector('summary').textContent = 'thought for ' + secs(Math.max(0, t - thinkT0));
  curThink = null;
}

// Token problems must never be silent: any 401 from the API shows a banner at the top of the page (not just a note in the log).
(function () {
  const _fetch = window.fetch.bind(window);
  function banner(msg) {
    let b = document.getElementById('token-banner');
    if (!b) {
      // Fixed, not a body child in the flow: the / page's body is a flex ROW, so a prepended block became a
      // full-height red column beside the sidebar (the whole chat pane on a phone). A one/two-line strip
      // across the top instead, under the notch (safe-area), with a close button.
      b = document.createElement('div'); b.id = 'token-banner'; b.setAttribute('role', 'alert');
      b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:9999;display:flex;align-items:flex-start;gap:8px;'
        + 'padding:calc(env(safe-area-inset-top,0px) + 8px) 12px 8px;background:#b3261e;color:#fff;'
        + 'font:600 14px/1.3 system-ui,sans-serif;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.35);'
        + 'max-height:30vh;overflow:auto';
      const text = document.createElement('span'); text.id = 'token-banner-text'; text.style.flex = '1 1 auto';
      const close = document.createElement('button'); close.type = 'button'; close.textContent = '×';
      close.setAttribute('aria-label', 'Dismiss');
      close.style.cssText = 'flex:none;background:none;border:0;color:#fff;font:600 22px/1 system-ui,sans-serif;padding:0 4px;cursor:pointer';
      close.onclick = e => { e.stopPropagation(); b.remove(); };
      b.append(text, close);
      b.onclick = () => { if (window.openSettings) window.openSettings('token'); else { const t = document.getElementById('token'); if (t) t.focus(); } };
      document.body.append(b);
    }
    b.querySelector('#token-banner-text').textContent = msg + ' Tap to enter it.';
  }
  window.fetch = async (...a) => {
    const r = await _fetch(...a);
    if (r.status === 401 && String(a[0]).includes('/api/')) {
      const has = !!localStorage.getItem('aurora_web_token');
      banner(has ? 'The server REJECTED the saved access token — paste the correct one in Settings and press Save.'
                 : 'No access token is saved in this browser — paste it in Settings and press Save. Nothing was loaded or sent.');
    }
    return r;
  };
})();
const getToken = () => localStorage.getItem('aurora_web_token') || '';
$('token').value = getToken();
$('token').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('token-save').click(); } });
// R450 (S11): chats and notes cached for offline reading are dropped when the token changes or is refused
async function clearOfflineData() {
  try {
    if (!window.caches) return;
    const c = await caches.open('aurora-web-v1');
    for (const k of await c.keys()) if (new URL(k.url).pathname.startsWith('/api/')) await c.delete(k);
  } catch (e) {}
}
$('token-save').onclick = async () => {
  const v = $('token').value.trim();
  if (v !== getToken()) await clearOfflineData();
  localStorage.setItem('aurora_web_token', v); location.reload();
};
const hdr = () => ({ 'Authorization': 'Bearer ' + getToken(), 'Content-Type': 'application/json' });
// R625: an address this server does not know = the page is newer than the server
const plainError = (r, d) => r.status === 404 && d.error === 'not found' ? 'Aurora was updated but not restarted yet: restart aurora-web, then try again' : d.error || 'HTTP ' + r.status;
async function post(path, body) {
  let r;
  try { r = await fetch(path, { method: 'POST', headers: hdr(), body: JSON.stringify(body || {}) }); }
  catch (e) { netState('offline'); note('offline: not sent (it will work again when the connection is back)', true); return false; }   // R396: was an uncaught rejection, nothing on screen
  netState('ok');
  const d = await r.json().catch(() => ({}));
  if (!r.ok) note((plainError(r, d)), true);
  return r.ok;
}

function note(text, err, old) {   // old: replayed from before the page opened
  const d = add('msg note' + (err ? ' err' : ''), text);
  if (err && !old && window.AURORA_CHAT) requestAnimationFrame(() => { if (!inView(d)) errToast(text); });   // R678: the chat may be covered or scrolled away
  return d;
}
function inView(d) { const r = d.getBoundingClientRect(), l = log.getBoundingClientRect(); return !!d.getClientRects().length && r.top >= l.top - 2 && r.bottom <= l.bottom + 2 && !document.querySelector('dialog:modal'); }
let errToastT = 0;
function errToast(text) {
  let t = document.getElementById('err-toast');
  if (!t) { t = document.createElement('div'); t.id = 'err-toast'; t.setAttribute('role', 'alert'); t.title = 'Dismiss'; t.popover = 'manual'; t.onclick = () => shut(); document.body.append(t); }
  const shut = () => { if (t.hidePopover && t.matches(':popover-open')) t.hidePopover(); else if (!t.showPopover) t.hidden = true; };
  t.textContent = text.length > 200 ? text.slice(0, 199) + '…' : text; shut();
  if (t.showPopover) t.showPopover(); else t.hidden = false;   // a popover lies above an open window too
  clearTimeout(errToastT); errToastT = setTimeout(shut, 8000);
}
// R678: a failure of the model or of Aurora: one sentence, the raw text folded under it
function errorNote(raw, old) {
  const kind = raw.startsWith('provider error: ') ? 'The model did not answer' : 'Something went wrong';
  const rest = raw.replace(/^(provider )?error: /, '');
  if (rest.length <= 120 && !rest.includes('{')) return note(raw, true, old);
  const code = /HTTP (\d{3})/.exec(rest), said = /"message"\s*:\s*"((?:[^"\\]|\\.)*)"/.exec(rest);
  const why = said ? said[1].replace(/\\(.)/g, '$1') : rest.split('{')[0].split('\n')[0];
  const short = kind + (code ? ' (HTTP ' + code[1] + ')' : '') + ': ' + (why.length > 140 ? why.slice(0, 139) + '…' : why);
  const d = note(short, true, old), more = document.createElement('details'), s = document.createElement('summary'), pre = document.createElement('pre');
  s.textContent = 'Details'; pre.textContent = raw; more.append(s, pre); d.append(more); scroll(); return d;
}
function add(cls, text) {
  const d = document.createElement('div'); d.className = cls; d.textContent = text;
  log.append(d); scroll(); return d;
}
// v1 scrolls the page; /v2 scrolls the log box (AURORA_LOG_SCROLLS) and keeps following the end only while the reader is at the end.
let stick = true;
log.addEventListener('scroll', () => { stick = log.scrollHeight - log.scrollTop - log.clientHeight < 80; const j = document.getElementById('jump'); if (j) j.hidden = stick; }, { passive: true });
let replaying = false, actsDue = false;   // R683: a page that opens replays the log: laid out once at its end
function scroll() {
  if (replaying) return;
  if (!window.AURORA_LOG_SCROLLS) { window.scrollTo({ top: document.body.scrollHeight }); return; }
  if (stick) log.scrollTop = log.scrollHeight;
}

// Fences and `code` only: the rest stays plain text, nothing from the model is ever HTML.
function render(el, raw) {
  el.textContent = '';
  raw.split(/(```[\s\S]*?(?:```|$))/g).forEach(part => {
    if (part.startsWith('```')) {
      const pre = document.createElement('pre'), code = document.createElement('code');
      code.textContent = part.replace(/^```[^\n]*\n?/, '').replace(/```$/, '');
      pre.append(code); el.append(pre);
    } else part.split(/(`[^`\n]+`)/g).forEach(p => {
      if (/^`[^`\n]+`$/.test(p)) { const c = document.createElement('code'); c.textContent = p.slice(1, -1); el.append(c); }
      else el.append(document.createTextNode(p));
    });
  });
}
// R439: Markdown, a CommonMark/GFM subset built with DOM nodes only (textContent), so nothing from the model or a
// note can become HTML or script; links only http(s) and mailto. Blocks: ATX and === headings, ``` and ~~~ fences,
// indented code, quotes holding any block, nested/loose/ordered(start)/task lists, GFM tables (alignment, \|, code
// with |), rules. Inline: code spans of any backtick run, ***strong em***, ** __ * _ ~~, links with titles, images
// as links, <autolinks>, bare URLs, <br>, backslash escapes, entities. A failure shows the raw text instead.
const MD_DEPTH = 16, MD_URL = /^(https?:\/\/|mailto:)/i;
const MD_ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0' };
function mdEnt(s) {
  return s.indexOf('&') < 0 ? s : s.replace(/&(#x[0-9a-f]{1,6}|#[0-9]{1,7}|[a-z]{2,6});/gi, (m, n) => {
    const k = n.toLowerCase();
    if (k[0] !== '#') return MD_ENT[k] || m;
    const c = k[1] === 'x' ? parseInt(k.slice(2), 16) : parseInt(k.slice(1), 10);
    return c > 0 && c < 0x110000 ? String.fromCodePoint(c) : m;
  });
}
function inline(parent, t, depth, noLink) {
  depth = depth || 0;
  if (depth > MD_DEPTH) { parent.append(t); return; }
  let buf = '', i = 0;
  const flush = () => { if (buf) { parent.append(mdEnt(buf)); buf = ''; } };
  const at = (re, k) => { re.lastIndex = k; return re.exec(t); };
  const add = el => { flush(); parent.append(el); return el; };
  while (i < t.length) {
    const c = t[i], prev = i ? t[i - 1] : ' ';
    if (c === '\\' && i + 1 < t.length) {
      if (t[i + 1] === '\n') { add(document.createElement('br')); i += 2; continue; }
      if (/[!-\/:-@\[-`{-~]/.test(t[i + 1])) { buf += t[i + 1]; i += 2; continue; }
    }
    if (c === '`') {
      const run = at(/`+/y, i)[0];
      let j = i + run.length, end = -1;
      while ((j = t.indexOf(run, j)) >= 0) { if (t[j + run.length] !== '`' && t[j - 1] !== '`') { end = j; break; } j += run.length; while (t[j] === '`') j++; }
      if (end < 0) { buf += run; i += run.length; continue; }
      let code = t.slice(i + run.length, end).replace(/\n/g, ' ');
      if (/^ .*[^ ].* $/.test(code)) code = code.slice(1, -1);
      const el = document.createElement('code'); el.textContent = code; add(el); i = end + run.length; continue;
    }
    if (c === '<') {
      const al = at(/<((?:https?:\/\/|mailto:)[^\s<>]+)>/iy, i);
      if (al && !noLink) { const a = document.createElement('a'); a.href = al[1]; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.textContent = al[1]; add(a); i += al[0].length; continue; }
      const br = at(/<br\s*\/?>/iy, i);
      if (br) { add(document.createElement('br')); i += br[0].length; continue; }
    }
    if ((c === '[' || (c === '!' && t[i + 1] === '[')) && !noLink) {
      const img = c === '!', s0 = i + (img ? 1 : 0);
      let k = s0 + 1, lvl = 1;
      for (; k < t.length && lvl; k++) { if (t[k] === '\\') { k++; continue; } if (t[k] === '[') lvl++; else if (t[k] === ']') lvl--; }
      const close = k - 1;
      if (!lvl && t[k] === '(') {
        let m = k + 1, pl = 1;
        for (; m < t.length && pl; m++) { if (t[m] === '\\') { m++; continue; } if (t[m] === '(') pl++; else if (t[m] === ')') pl--; if (t[m] === '\n' && t[m - 1] === '\n') break; }
        if (!pl) {
          const label = t.slice(s0 + 1, close), inner = t.slice(k + 1, m - 1).trim();
          const um = /^(?:<([^>]*)>|(\S+))(?:\s+(?:"([^"]*)"|'([^']*)'|\(([^)]*)\)))?$/.exec(inner) || [];
          const url = (um[1] != null ? um[1] : um[2] || '').replace(/\\(.)/g, '$1'), title = um[3] || um[4] || um[5] || '';
          if (MD_URL.test(url)) {
            const a = document.createElement('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; if (title) a.title = title;
            if (img) { a.className = 'md-img'; a.textContent = '🖼 ' + (label || 'image'); } else inline(a, label, depth + 1, true);
            add(a);
          } else { flush(); inline(parent, label, depth + 1, true); }   // an unsafe or empty link keeps its words, not its target
          i = m; continue;
        }
      }
    }
    if (c === '*' || c === '_' || c === '~') {
      const run = at(c === '*' ? /\*+/y : c === '_' ? /_+/y : /~+/y, i)[0], next = t[i + run.length] || ' ';
      const n = c === '~' ? (run.length === 2 ? 2 : 0) : Math.min(run.length, 3);
      const canOpen = n && !/\s/.test(next) && (c !== '_' || !/[\p{L}\p{N}]/u.test(prev));
      if (canOpen && run.length === n) {
        const d = c.repeat(n);
        let j = i + n, end = -1;
        while ((j = t.indexOf(d, j)) >= 0) {
          const after = t[j + n] || ' ', before = t[j - 1];
          if (j > i + n && !/\s/.test(before) && after !== c && t[j - 1] !== c && (c !== '_' || !/[\p{L}\p{N}]/u.test(after))) { end = j; break; }
          j += 1;
        }
        if (end > 0) {
          const inner = t.slice(i + n, end);
          let el, host;
          if (c === '~') el = host = document.createElement('del');
          else if (n === 1) el = host = document.createElement('em');
          else if (n === 2) el = host = document.createElement('strong');
          else { el = document.createElement('strong'); host = document.createElement('em'); el.append(host); }
          inline(host, inner, depth + 1, noLink); add(el); i = end + n; continue;
        }
      }
      buf += run; i += run.length; continue;
    }
    if (!noLink && (c === 'h' || c === 'w') && !/[\p{L}\p{N}\/]/u.test(prev)) {
      const u = at(/(?:https?:\/\/|www\.)[^\s<>"'`]+/iy, i);
      if (u) {
        let url = u[0];
        while (/[.,;:!?*_~'"]$/.test(url) || (url.endsWith(')') && (url.match(/\(/g) || []).length < (url.match(/\)/g) || []).length)) url = url.slice(0, -1);
        if (/^www\./i.test(url) ? /^www\.[^.\/]+\.[a-z]{2,}/i.test(url) : url.length > 10) {
          const a = document.createElement('a'); a.href = /^www\./i.test(url) ? 'https://' + url : url; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.textContent = url;
          add(a); i += url.length; continue;
        }
      }
    }
    if (c === ' ' && t.startsWith('  \n', i)) { add(document.createElement('br')); i += 3; while (t[i] === ' ') i++; continue; }   // two spaces: a hard break
    buf += c; i++;
  }
  flush();
}
const mdInd = l => { let w = 0; for (const ch of l) { if (ch === ' ') w++; else if (ch === '\t') w += 4 - (w % 4); else break; } return w; };
function mdStrip(l, n) {   // drop n columns of leading white space
  let w = 0, k = 0;
  while (k < l.length && w < n && (l[k] === ' ' || l[k] === '\t')) { w += l[k] === '\t' ? 4 - (w % 4) : 1; k++; }
  return (w > n ? ' '.repeat(w - n) : '') + l.slice(k);
}
const MD_FENCE = /^ {0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)[^`]*$/, MD_HR = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/, MD_ATX = /^ {0,3}(#{1,6})(?:[ \t]+|$)(.*?)(?:[ \t]+#+)?[ \t]*$/,
      MD_LI = /^([ \t]*)([-*+]|(\d{1,9})([.)]))([ \t]+|$)(.*)$/, MD_QUOTE = /^ {0,3}>/;
function mdCells(l) {   // split a table row on | outside `code` and not \|
  const out = []; let cell = '', tick = 0;
  let s = l.trim().replace(/^\|/, '');
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);   // no lookbehind: older Safari
  for (let k = 0; k < s.length; k++) {
    const ch = s[k];
    if (ch === '\\' && s[k + 1] === '|') { cell += '|'; k++; continue; }
    if (ch === '`') { let r = 0; while (s[k + r] === '`') r++; tick = tick === r ? 0 : tick || r; cell += s.slice(k, k + r); k += r - 1; continue; }
    if (ch === '|' && !tick) { out.push(cell.trim()); cell = ''; continue; }
    cell += ch;
  }
  out.push(cell.trim()); return out;
}
const mdDelim = l => /\|/.test(l) || /^\s*:?-+:?\s*$/.test(l) ? mdCells(l) : null;
function mdTableAt(lines, k) {
  if (k + 1 >= lines.length || !/\|/.test(lines[k]) || mdInd(lines[k]) > 3) return false;
  const d = mdDelim(lines[k + 1]);
  return !!d && d.length === mdCells(lines[k]).length && d.every(x => /^:?-+:?$/.test(x));   // GFM: one delimiter per header cell
}
function mdStarts(lines, k, inPara) {   // does a new block start on line k (so a paragraph ends there)?
  const l = lines[k];
  if (MD_FENCE.test(l) || MD_ATX.test(l) || MD_HR.test(l) || MD_QUOTE.test(l) || mdTableAt(lines, k)) return true;
  const m = MD_LI.exec(l);
  return !!m && mdInd(l) < 4 && m[6].trim() !== '' && (!inPara || !m[3] || m[3] === '1');
}
function mdBlocks(parent, lines, base, opts, depth) {
  if (depth > MD_DEPTH) { const p = document.createElement('p'); p.textContent = lines.join('\n'); parent.append(p); return; }
  const mk = (tag, text) => { const e = document.createElement(tag); if (text != null) inline(e, text); parent.append(e); return e; };
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*$/.test(l)) { i++; continue; }
    let m;
    if ((m = MD_FENCE.exec(l))) {
      const fi = mdInd(l), mark = m[1], buf = [];
      const closeRe = new RegExp('^ {0,3}' + (mark[0] === '`' ? '`' : '~') + '{' + mark.length + ',}[ \\t]*$');
      i++;
      while (i < lines.length && !closeRe.test(lines[i])) buf.push(mdStrip(lines[i++], fi));
      i++;
      const pre = mk('pre'), code = document.createElement('code'); code.textContent = buf.join('\n');
      const lang = (m[2] || '').replace(/[^\w+#.-]/g, ''); if (lang) { code.className = 'language-' + lang; pre.dataset.lang = lang; }
      pre.append(code); continue;
    }
    if (mdInd(l) >= 4) {   // indented code
      const buf = [];
      while (i < lines.length && (mdInd(lines[i]) >= 4 || /^\s*$/.test(lines[i]))) buf.push(mdStrip(lines[i++], 4));
      while (buf.length && !buf[buf.length - 1].trim()) buf.pop();
      const pre = mk('pre'), code = document.createElement('code'); code.textContent = buf.join('\n'); pre.append(code); continue;
    }
    if ((m = MD_ATX.exec(l))) { mk('h' + m[1].length, m[2]); i++; continue; }
    if (MD_HR.test(l)) { mk('hr'); i++; continue; }
    if (MD_QUOTE.test(l)) {
      const inner = [];
      while (i < lines.length && (MD_QUOTE.test(lines[i]) || (!/^\s*$/.test(lines[i]) && inner.length && inner[inner.length - 1].trim() && !mdStarts(lines, i, true))))
        inner.push(lines[i].replace(/^ {0,3}> ?/, '')), i++;
      mdBlocks(mk('blockquote'), inner, base + i - inner.length, null, depth + 1); continue;   // no task ticks inside a quote
    }
    if (mdTableAt(lines, i)) {
      const head = mdCells(lines[i]), align = mdCells(lines[i + 1]).map(x => /^:-*:$/.test(x) ? 'center' : /-:$/.test(x) ? 'right' : /^:/.test(x) ? 'left' : '');
      const t = mk('table'), th = document.createElement('thead'), tb = document.createElement('tbody'), cols = head.length;
      const row = (cells, tag) => { const tr = document.createElement('tr'); for (let k = 0; k < cols; k++) { const c = document.createElement(tag); inline(c, cells[k] || ''); if (align[k]) c.style.textAlign = align[k]; tr.append(c); } return tr; };
      th.append(row(head, 'th')); t.append(th); i += 2;
      while (i < lines.length && !/^\s*$/.test(lines[i]) && /\|/.test(lines[i]) && !MD_FENCE.test(lines[i])) tb.append(row(mdCells(lines[i++]), 'td'));
      if (tb.children.length) t.append(tb);
      continue;
    }
    if (MD_LI.test(l)) { i = mdList(parent, lines, i, base, opts, depth); continue; }
    // paragraph (=== under it: a heading); it ends at a blank line or where another block starts
    const buf = [l]; i++;
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !mdStarts(lines, i, true)) {
      if (/^ {0,3}=+[ \t]*$/.test(lines[i])) break;
      buf.push(lines[i++]);
    }
    if (i < lines.length && /^ {0,3}=+[ \t]*$/.test(lines[i])) { mk('h1', buf.join(' ').trim()); i++; continue; }
    mk('p', buf.map(x => x.replace(/^[ \t]+/, '')).join('\n').replace(/\\$/, ''));
  }
}
function mdList(parent, lines, i, base, opts, depth) {
  const first = MD_LI.exec(lines[i]), ordered = !!first[3], bullet = first[2], delim = first[4], mi = mdInd(lines[i]);
  const list = document.createElement(ordered ? 'ol' : 'ul');
  if (ordered && first[3] !== '1') list.start = parseInt(first[3], 10);
  parent.append(list);
  let loose = false;
  while (i < lines.length) {
    const m = MD_LI.exec(lines[i]), d = mdInd(lines[i]);
    if (!m || d < Math.max(0, mi - 1) || d > mi + 1) break;           // a sibling item sits at (about) the same indent
    if (!!m[3] !== ordered || (ordered ? m[4] !== delim : m[2] !== bullet) || MD_HR.test(lines[i])) break;
    const ci = mdInd(m[1] + m[2]) + Math.max(1, Math.min(m[5].length, 4)), start = i, body = [m[6]];
    i++;
    let blank = false;
    while (i < lines.length) {
      const l = lines[i];
      if (/^\s*$/.test(l)) { blank = true; body.push(''); i++; continue; }
      if (mdInd(l) >= ci) { body.push(mdStrip(l, ci)); i++; blank = false; continue; }
      if (MD_LI.test(l) && mdInd(l) > mi + 1) { body.push(mdStrip(l, mdInd(l))); i++; blank = false; continue; }   // nested under-indented ("1. a" then "  - b")
      if (blank) break;
      if (MD_LI.test(l) && mdInd(l) < ci) break;                   // the next item, or an outer list's
      if (mdStarts(lines, i, true)) break;
      body.push(l.trim()); i++;                                     // a lazy continuation line
    }
    while (body.length > 1 && body[body.length - 1] === '') body.pop();
    if (blank && i < lines.length && MD_LI.test(lines[i]) && Math.abs(mdInd(lines[i]) - mi) <= 1) loose = true;   // a blank line between items
    if (body.some((x, k) => x === '' && k + 1 < body.length && body[k + 1] !== '' && !MD_LI.test(body[k + 1]))) loose = true;   // or between paragraphs of one item
    const li = document.createElement('li'), tm = /^\[( |x|X)\](?:[ \t]+|$)/.exec(body[0]);
    if (tm) {   // R403: "- [ ] text" / "- [x] text"; a tick in View edits that line of the note
      const cb = document.createElement('input'), sp = document.createElement('span'), at = base + start, on = tm[1] !== ' ';
      cb.type = 'checkbox'; cb.checked = on; li.className = 'task' + (on ? ' done' : '');
      if (opts && opts.task) cb.onchange = () => opts.task(at, cb.checked); else cb.disabled = true;
      body[0] = body[0].slice(tm[0].length);
      const rest = document.createElement('div');
      mdBlocks(rest, body, base + start, opts, depth + 1);
      const p0 = rest.firstChild; if (p0 && p0.tagName === 'P') { sp.append(...p0.childNodes); p0.remove(); }
      cb.setAttribute('aria-label', sp.textContent.trim() || 'Task');   // R677
      let box = cb; if (!cb.disabled) { box = document.createElement('label'); box.className = 'tick'; box.append(cb); }   // R681: room to tap
      li.append(box, sp, ...rest.childNodes);
    } else mdBlocks(li, body, base + start, opts, depth + 1);
    list.append(li);
  }
  if (!loose) list.querySelectorAll(':scope>li>p').forEach(p => { p.replaceWith(...p.childNodes); });   // a tight list: no paragraph gaps
  else list.classList.add('loose');
  return i;
}
// R440: a note's one-line preview without the Markdown marks ("- [ ] milk **now**" -> "☐ milk now")
function mdPlain(t) {
  return String(t || '').replace(/(^|\s)(?:[-*+]|\d{1,9}[.)])\s+\[( |x|X)\]\s*/g, (m, p, x) => p + (x === ' ' ? '☐ ' : '☑ '))
    .replace(/(^|\s)(?:[-*+]|\d{1,9}[.)]|#{1,6}|>)\s+/g, '$1').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/(\*\*|__|~~|`+)(?=\S)([^]*?\S)\1/g, '$2').replace(/(^|[^\w*])[*_](?=\S)([^*_]*?\S)[*_](?!\w)/g, '$1$2').replace(/\s+/g, ' ').trim();
}
function mdRender(el, raw, opts) {
  el.textContent = ''; el.classList.add('md');
  const text = String(raw == null ? '' : raw).replace(/\r\n?/g, '\n');
  try { mdBlocks(el, text.split('\n'), 0, opts, 0); }
  catch (e) { el.textContent = text; console.error('markdown', e); }   // R439: never lose the text
}
$('hide-tools').checked = localStorage.getItem('aurora_web_hide_tools') !== '0';
const applyHideTools = () => document.body.classList.toggle('hide-tools', $('hide-tools').checked);
applyHideTools();
$('hide-tools').onchange = () => { localStorage.setItem('aurora_web_hide_tools', $('hide-tools').checked ? '1' : '0'); applyHideTools(); scroll(); };
const mdOn = () => localStorage.getItem('aurora_web_md') !== '0';
function show(el, raw) { el._raw = raw; if (mdOn()) mdRender(el, raw); else { el.classList.remove('md'); render(el, raw); } }
$('md-on').checked = mdOn();
$('md-on').onchange = e => { localStorage.setItem('aurora_web_md', e.target.checked ? '1' : '0'); log.querySelectorAll('.msg.reply').forEach(el => { show(el, el._raw); showWorkspaceFiles(el, el._raw); }); };
let raf = 0;
// A reply's last chunk is painted on the next animation frame; anything that ends the reply (done, a tool call, a new message, a reset) paints it first.
// R392 (P2): while it streams, the finished blocks (up to the last blank line outside a code fence) are drawn once and
// only the open tail is redrawn each frame; the end of the reply draws it whole once, so the result is the same.
function flushCur() { if (cur) { cur.head = null; show(cur.el, cur.raw); showWorkspaceFiles(cur.el, cur.raw); lastReplyRaw = cur.raw; lastReplyEl = cur.el; } }   // R413: once, when the reply is whole
// R693: the end of the last finished block after `from` (itself such an end): one forward pass, tracking ``` and ~~~ fences
function commitPoint(raw, from) {
  let open = null, cut = from;
  for (let s = from, e; (e = raw.indexOf('\n', s)) >= 0; s = e + 1) {
    if (e === s) {   // a blank line; a list or indented block may go on after it
      if (!open && s - 1 > from && !/^([ \t]|[-*+] |\d{1,9}[.)] )/.test(raw.slice(s + 1, s + 39))) cut = s + 1;
      continue;
    }
    const l = raw.slice(s, e), m = /^ {0,3}(`{3,}|~{3,})/.exec(l);
    if (!m) continue;
    if (!open) open = m[1];
    else if (m[1][0] === open[0] && m[1].length >= open.length && /^ {0,3}[`~]+[ \t]*$/.test(l)) open = null;
  }
  return cut;
}
function paintStreaming() {
  if (!mdOn()) { show(cur.el, cur.raw); return; }
  if (!cur.head) {
    cur.el.textContent = ''; cur.el.classList.add('md'); cur.el._raw = cur.raw;
    cur.head = document.createElement('div'); cur.tail = document.createElement('div'); cur.head.className = 'mdpart'; cur.done = 0;
    cur.el.append(cur.head, cur.tail);
  }
  const cut = commitPoint(cur.raw, cur.done);
  if (cut > cur.done) { const d = document.createElement('div'); d.className = 'mdpart'; mdRender(d, cur.raw.slice(cur.done, cut)); cur.head.append(d); cur.done = cut; }
  mdRender(cur.tail, cur.raw.slice(cur.done)); cur.tail.classList.add('mdpart'); cur.el._raw = cur.raw;
}
function paint() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (cur) paintStreaming(); scroll(); }); }
{ const st = document.createElement('style'); st.textContent = '.mdpart>*+*,.mdpart+.mdpart,.msg.md>.mdpart+.mdpart{margin-top:12px}.mdpart:empty{display:none}'; document.head.append(st); }

function details(summary, body, cls) {
  const d = document.createElement('details'); if (cls) d.className = cls;
  const s = document.createElement('summary'), p = document.createElement('pre');
  s.textContent = summary; p.textContent = body; d.append(s, p); log.append(d); scroll(); return d;
}
const plainValue = v => v !== null && typeof v === 'object' ? JSON.stringify(v, null, 1) : String(v);   // R636: never "[object Object]"
const argLine = a => { const v = Object.values(a || {})[0]; return v ? plainValue(v).split('\n')[0].slice(0, 120) : ''; };

let qEdit = null;   // R621: {t: the text as queued, v: what is typed}
let queued = [];   // messages waiting behind the running turn, oldest first (R373)
function paintQueue() {
  const was = $('queue').querySelector('textarea'), caret = was && document.activeElement === was ? [was.selectionStart, was.selectionEnd] : null;
  if (qEdit && !qEdit.saving && !queued.includes(qEdit.t)) {   // R683: it started, or was removed, while being edited
    if (qEdit.v.trim() && qEdit.v !== qEdit.t) note('that message is no longer waiting, so your edit was not applied: ' + qEdit.v, true);
    qEdit = null;
  }
  const q = $('queue'); q.hidden = !queued.length; q.replaceChildren();
  if (!queued.length) return;
  const h = document.createElement('span'); h.className = 'cap'; h.textContent = 'Queued (' + queued.length + ')'; q.append(h);
  queued.forEach((t, i) => {
    const r = document.createElement('div'); r.className = 'q-item';
    if (qEdit && qEdit.t === t) {   // R621: the edit survives a repaint
      const inp = document.createElement('textarea'); inp.className = 'grow'; inp.rows = 2; inp.value = qEdit.v; inp.setAttribute('aria-label', 'Edit the queued message');
      inp.oninput = () => { if (qEdit) qEdit.v = inp.value; };
      const end = () => { qEdit = null; paintQueue(); };
      const save = async () => { const v = inp.value.trim(), mine = qEdit; if (!v || v === t) return end(); mine.saving = true; if (await post('/api/queue/edit', { position: i + 1, text: t, new: v })) end(); else { mine.saving = false; paintQueue(); } };
      inp.onkeydown = e => { if (e.key === 'Escape') end(); else if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); save(); } };
      const ok = document.createElement('button'); ok.type = 'button'; ok.className = 'btn'; ok.textContent = 'Save'; ok.onclick = save;
      const no = document.createElement('button'); no.type = 'button'; no.className = 'btn'; no.textContent = 'Cancel'; no.onclick = end;
      r.append(inp, ok, no); q.append(r);
      if (caret) { inp.focus(); inp.setSelectionRange(...caret); } else if (qEdit.fresh) { qEdit.fresh = false; inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
      return;
    }
    const s = document.createElement('span'); s.className = 'grow'; s.textContent = t; r.append(s);
    const x = iconBtn('qx', 'Remove from the queue', ICO.x); x.onclick = () => post('/api/queue/cancel', { position: i + 1, text: t });   // R418 (I2)
    const ed = iconBtn('qe', 'Edit', ICO.edit); ed.onclick = () => { qEdit = { t, v: t, fresh: true }; paintQueue(); };
    const nw = iconBtn('qn', 'Answer this now, then go on with the reply', 'M12 19V5M6 11l6-6 6 6'); nw.onclick = () => post('/api/queue/now', { position: i + 1, text: t });
    r.append(nw, ed, x); q.append(r);
  });
}
let replayUntil = 0;   // R392 (P3): events up to this id are a replay of the log; their side effects (requests) are skipped
const live_ = ev => ev.id > replayUntil;
let lastUser = null, lastUserText = '', editMode = false, lastReplyRaw = '', lastReplyEl = null, turnOutputs = [], pendingMark = '';   // R392: edit and resend / regenerate
// R436: the reply actions are house icon buttons (label hidden on a phone); Read aloud sits in the same row
const ICON_REGEN = '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>', ICON_EDIT = '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
      ICON_NOTE = '<path d="M6 3h9l4 4v14H6z"/><path d="M9 11h7M9 15h7"/>', ICON_SPEAK = '<path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16.5 8.5a5 5 0 0 1 0 7"/>',
      ICON_STOP = '<rect x="7" y="7" width="10" height="10" rx="1.5"/>', ICON_COPY = '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h9"/>';
function clearActs() { log.querySelectorAll('.acts').forEach(a => { a.querySelectorAll('.speak').forEach(sp => a.before(sp)); a.remove(); }); }
async function copyFrom(btn, txt) {
  let ok = false;
  try { await navigator.clipboard.writeText(txt); ok = true; } catch (e) {
    const t = document.createElement('textarea'); t.value = txt; t.style.position = 'fixed'; t.style.opacity = '0';
    document.body.append(t); t.select(); try { ok = document.execCommand('copy'); } catch (e2) {} t.remove();
  }
  btn.querySelector('span').textContent = ok ? 'Copied' : 'Copy failed'; btn.classList.add('said');
  clearTimeout(btn.saidT); btn.saidT = setTimeout(() => { btn.querySelector('span').textContent = 'Copy'; btn.classList.remove('said'); }, 2000);
}
// R617: a command the denylist refused, for the user to run themselves. Copy only: the page never runs it.
function blockedCard(ev) {
  const b = ev.blocked, d = add('msg note blocked', '');
  const line = (tag, text) => { const e = document.createElement(tag); e.textContent = text; d.append(e); return e; };
  line('strong', "Aurora can't run this from the web page");
  line('pre', b.command);
  if (b.cwd) line('div', 'in ' + b.cwd);
  line('div', 'Nothing was run. You can run it yourself in a terminal; read it first. Rule: ' + ev.rule);
  if (b.redacted) line('div', 'A likely secret is hidden, so it cannot be copied.');
  else { const cp = actBtn('Copy', 'Copy this command', ICON_COPY); cp.onclick = () => copyFrom(cp, b.command); d.append(cp); }
  scroll();
}
function addActs() {
  clearActs(); if (!window.AURORA_CHAT || !lastUser) return;
  const a = document.createElement('div'); a.className = 'acts';
  const re = actBtn('Regenerate', 'Ask again for a new reply to your last message', ICON_REGEN);
  re.onclick = () => post('/api/retry', { temperature: pageTemperature() });
  const ed = actBtn('Edit', 'Change your last message and send it again', ICON_EDIT);
  ed.onclick = () => { const t = $('text'); if (!editMode) editStash = t.value; editMode = true; G('editing').hidden = false; t.value = lastUserText; t.dispatchEvent(new Event('input')); t.focus(); };
  const sp = [...log.querySelectorAll('.speak')].pop();
  if (sp && (lastUser.compareDocumentPosition(sp) & Node.DOCUMENT_POSITION_FOLLOWING)) a.append(sp);
  a.prepend(re, ed);
  if (lastReplyRaw) {   // R609: the last reply's text (its markdown) goes to the clipboard
    const cp = actBtn('Copy', 'Copy this reply to the clipboard', ICON_COPY), txt = lastReplyRaw;
    cp.onclick = () => copyFrom(cp, txt);
    a.prepend(cp);
  }
  if (lastReplyRaw) {   // R418 (I3): keep the reply as a note that links back to this chat
    const sv = actBtn('Save (full chat) as note', 'Save this reply as a note and download the chat as HTML', ICON_NOTE);
    const raw = lastReplyRaw;
    // R426: the reply becomes a note AND the chat downloads as HTML, and both are said in the chat
    sv.onclick = async () => {
      const sid = $('sid').dataset.full || '', title = raw.replace(/[#*`>_]/g, '').trim().split('\n')[0].slice(0, 60);
      sv.disabled = true;
      if (!(await post('/api/notes/create', { title, text: raw, source_session: sid }))) { sv.disabled = false; return; }
      sv.querySelector('span').textContent = 'Saved';
      const row = chatRows.find(r => r.id === sid), got = sid && await downloadChat(sid, 'brief', (row && row.first) || title);
      note('saved as a note (Notes › Personal)' + (got ? ' and downloaded the chat as HTML' : ''));
    };
    a.insertBefore(sv, sp && sp.parentNode === a ? sp : null);
  }
  log.append(a);
}
// R418 (F2): one dim line under a reply: tokens in and out, cost when the provider charges, time taken
function turnLine(t) {
  if (!t.input && !t.output) return;
  const d = document.createElement('div'); d.className = 'turnline';
  d.textContent = [fmtTok(t.input) + ' in', fmtTok(t.output) + ' out', t.cost ? '$' + (t.cost < 0.01 ? t.cost.toFixed(4) : t.cost.toFixed(3)) : '', t.secs != null ? secs(t.secs) : ''].filter(Boolean).join(' · ');
  log.append(d);
}
// R418 (I1): the words a chat was found by are marked in it, and the first one is scrolled to
function markMatches(q) {
  const needle = q.toLowerCase(), hits = [], w = document.createTreeWalker(log, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) if (n.nodeValue.toLowerCase().includes(needle) && n.parentNode.closest('.msg, details') && !n.parentNode.closest('mark, button')) hits.push(n);   // R683: the words of the chat, not of its buttons
  for (const n of hits) {
    const f = document.createDocumentFragment(), v = n.nodeValue, lv = v.toLowerCase(); let at = 0, k;
    while ((k = lv.indexOf(needle, at)) >= 0) { f.append(v.slice(at, k)); const m = document.createElement('mark'); m.textContent = v.slice(k, k + needle.length); f.append(m); at = k + needle.length; }
    f.append(v.slice(at)); n.replaceWith(f);
  }
  const first = log.querySelector('mark'); if (first) { stick = false; first.scrollIntoView({ block: 'center' }); }
}
// R418 (I5): the last messages of the chat are kept on this device, so it can be read again offline
const CHAT_COPY_KEY = 'aurora_web_chat_copy';
function saveChatCopy() {
  if (!window.AURORA_CHAT) return;
  const msgs = [...log.querySelectorAll('.msg.user,.msg.reply')].filter(e => !e.classList.contains('offline-copy')).slice(-50)
    .map(e => ({ r: e.classList.contains('user') ? 'user' : 'reply', t: (e._raw != null ? e._raw : e.textContent).slice(0, 20000) }));
  try { if (msgs.length) localStorage.setItem(CHAT_COPY_KEY, JSON.stringify({ sid: $('sid').dataset.full || '', at: Date.now(), msgs })); } catch (e) {}
}
function showChatCopy() {
  if (!window.AURORA_CHAT || log.childElementCount) return;
  let c; try { c = JSON.parse(localStorage.getItem(CHAT_COPY_KEY) || 'null'); } catch (e) { c = null; }
  if (!c || !Array.isArray(c.msgs) || !c.msgs.length) return;
  const h = add('note offline-copy', 'Offline: your last chat as it was ' + new Date(c.at).toLocaleString() + ' (read only)');
  h.classList.add('offline-copy');
  for (const m of c.msgs) { const el = add('msg ' + m.r + ' offline-copy', ''); if (m.r === 'user') el.textContent = m.t; else show(el, m.t); }
}
addEventListener('pagehide', saveChatCopy);
let editStash = '';   // R691: what was in the box when Edit was pressed
function dropEdit() { editMode = false; const e = G('editing'); if (e) e.hidden = true; }
function endEdit() {   // sent or cancelled: the box gets back what it held before
  if (!editMode) return;
  dropEdit(); const t = $('text'); t.value = editStash; editStash = ''; t.style.height = ''; t.dispatchEvent(new Event('input'));
}
// R691: the chat on screen is gone (New Chat, a resume, a restarted server): nothing of it stays behind
function forgetChat() {
  clearInterval(thinkTimer); cur = curThink = null; tools = []; thinkText = ''; turnTools = []; queued = []; paintQueue();
  lastUser = null; lastUserText = ''; lastReplyRaw = ''; lastReplyEl = null; turnOutputs = []; actsDue = false;
}
const picturesTag = n => n ? '  [' + n + ' picture' + (n > 1 ? 's' : '') + ']' : '';
function dequeue(text) { const k = queued.indexOf(text); if (k >= 0) { queued.splice(k, 1); paintQueue(); } }
function handle(ev) {
  replaying = ev.id < replayUntil;
  if (actsDue && ev.type !== 'state') { actsDue = false; if (ev.type !== 'user') addActs(); }
  switch (ev.type) {
    case 'queued': queued.splice(ev.position ? ev.position - 1 : queued.length, 0, ev.text); paintQueue(); break;
    case 'queue_cancel': if (queued[ev.position - 1] === ev.text) { queued.splice(ev.position - 1, 1); paintQueue(); } else dequeue(ev.text); break;
    case 'output': if (ev.name) turnOutputs.push('~/.aurora/workspace/outputs/' + ev.name); break;   // R418 (F4)
    case 'queue_edit': if (queued[ev.position - 1] === ev.text) { queued[ev.position - 1] = ev.new; paintQueue(); } break;
    case 'queue_first': if (queued[ev.position - 1] === ev.text) { queued.unshift(queued.splice(ev.position - 1, 1)[0]); paintQueue(); } break;
    case 'skills': if (live_(ev)) paintSkills(); break;
    case 'queue_cleared': queued = []; paintQueue(); note(ev.count + ' queued message' + (ev.count === 1 ? '' : 's') + ' dropped (Stop)'); break;
    case 'user': if (live_(ev) && G('skills')) { skillsOpen(); }
      dequeue(ev.queued || ev.text); if (editMode && live_(ev) && fromOther(ev.client)) { dropEdit(); note('a newer message arrived: Send now adds a new message'); } setBusy(true, fromOther(ev.client)); stick = true; flushCur(); endThink(ev.t); thinkText = ''; turnTools = []; cur = null; clearActs(); lastReplyRaw = ''; lastReplyEl = null; turnOutputs = []; lastUserText = ev.text; lastUser = add('msg user', ev.text + picturesTag(ev.images)); break;
    case 'retry': clearActs(); if (lastUser && lastUser.parentNode === log) { while (lastUser.nextSibling) lastUser.nextSibling.remove(); lastUser.remove(); } lastUser = null; cur = null;
      if (live_(ev) && (ev.images || ev.notes)) note('sent again with ' + [ev.images && ev.images + ' picture' + (ev.images > 1 ? 's' : ''), ev.notes && ev.notes + ' note/file' + (ev.notes > 1 ? 's' : '')].filter(Boolean).join(' and '));   // R418 (I4)
      break;
    case 'plan': planShow(ev.on); break;
    case 'state': ctx(ev.context); if (live_(ev)) refreshModel(); break;
    case 'text':
      endThink(ev.t);
      if (!cur) { cur = { el: add('msg reply', ''), raw: '' }; live('writing…'); }
      cur.raw += ev.text; paint(); break;
    case 'think':
      if (!curThink) {
        if (thinkText) thinkText += '\n\n'; curThink = details('thinking…', ''); curThink._txt = curThink.querySelector('pre').appendChild(document.createTextNode('')); thinkT0 = ev.t; thinkSeen = Date.now();
        const sm = curThink.querySelector('summary');
        const tick = () => { sm.textContent = 'thinking… ' + secs((Date.now() - thinkSeen) / 1000); live('thinking…'); };
        thinkTimer = setInterval(tick, 1000); tick();
      }
      curThink._txt.appendData(ev.text); thinkText += ev.text; if (liveOpen) paintThinkSoon(); break;
    case 'tool_start': flushCur(); endThink(ev.t); cur = null;
      live('running ' + ev.name + '…');
      turnTools.push('$ ' + ev.name + ' ' + argLine(ev.args)); if (liveOpen) paintThink();
      tools.push({ name: ev.name, el: details(ev.name + ' ' + argLine(ev.args), JSON.stringify(ev.args, null, 1), 'tool') }); break;
    case 'tool_result': {
      // parallel calls: a result belongs to the oldest call of the same name that has none yet
      const k = tools.findIndex(t => t.name === ev.name);
      if (k >= 0) { tools[k].el.querySelector('pre').textContent += '\n\n→ ' + ev.output; tools.splice(k, 1); }
      else details(ev.name + ' result', ev.output, 'tool');
      live('working…'); break; }
    case 'notify': if (ev.blocked) blockedCard(ev); else if (/^(provider )?error: /.test(ev.text)) errorNote(ev.text, !live_(ev)); else note(ev.text); break;
    case 'approve': showApproval(ev); break;
    case 'approve_done': closeApproval(ev.approval); break;
    case 'reset': setTimeout(paintOutbox, 0);   // R396: what waits to be sent stays on screen
      if (live_(ev) && G('skills')) { skillsOpen(); setTimeout(paintSkills, 0); } if (live_(ev)) endEdit(); flushCur(); log.textContent = ''; forgetChat(); break;
    case 'session': showSession(ev.session, !live_(ev)); break;
    case 'history': (ev.messages || []).forEach(m => {   // R689: the last exchange of a resumed chat can be copied, edited and asked again
        if (m.role === 'user') { lastUserText = m.text; lastUser = add('msg user', m.text + picturesTag(m.images)); lastReplyRaw = ''; lastReplyEl = null; }
        else { const el = add('msg reply', ''); show(el, m.text); showWorkspaceFiles(el, m.text); speakButton(false, el); lastReplyRaw = m.text; lastReplyEl = el; } });
      if (pendingMark) { markMatches(pendingMark); pendingMark = ''; } break;
    case 'prices': if (window.reopenModelMenu) reopenModelMenu(); break;
    case 'models': refreshModel(); break;   // R423: config.yaml's models changed
    case 'done': if (outbox.length) flushOutbox(); flushCur(); speakButton(live_(ev)); endThink(ev.t); cur = null; tools = []; setBusy(false); ctx(ev.context);
      if (turnOutputs.length) { const el = lastReplyEl || add('msg reply', ''); showWorkspaceFiles(el, (lastReplyRaw || '') + '\n' + turnOutputs.join('\n')); turnOutputs = []; }
      if (ev.turn && window.AURORA_CHAT) turnLine(ev.turn);
      if (replaying) actsDue = true; else addActs();
      if (live_(ev)) saveChatCopy(); if (live_(ev)) { refreshModel(); if (window.AURORA_CHAT) chatList(); } break;
  }
  if (actsDue && ev.id >= replayUntil) { actsDue = false; addActs(); }
  if (window.AURORA_LOG_SCROLLS) scroll();   // R678: whatever the event added after its first line is followed too
}
// Context meter: amber from 70%, red from 90% (the server compacts, or says so, after a turn that ends there: R645).
const G = id => document.getElementById(id);
function fmtTok(n) { return n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1000 ? (n / 1000).toFixed(n >= 1e4 ? 0 : 1) + 'k' : String(n); }
let lastCtx = {};
function ctx(c) {
  if (G('cost')) { const v = c && c.cost; G('cost').hidden = v == null; G('cost').textContent = v == null ? '' : v > 0 && v < 0.01 ? '<$0.01' : '$' + v.toFixed(2); }   // R626: not for a local model
  lastCtx = c || {};
  const used = c && c.used || 0, limit = c && c.limit || 0, pct = limit ? Math.min(100, Math.round(100 * used / limit)) : 0;
  const lvl = pct >= 90 ? 'bad' : pct >= 70 ? 'warn' : '';
  const n = c && c.compactions || 0;
  if (G('ctx-txt')) {   // (G: ids only the Chat page has, so the shared-ids test skips them)
    const lim = document.createElement('span'); lim.className = 'lim'; lim.textContent = limit ? ' / ' + fmtTok(limit) : '';
    G('ctx-txt').replaceChildren(fmtTok(used), lim, limit ? ' · ' + pct + '%' : '');
    $('ctx').className = 'tag ' + lvl;
    const fold = G('ctx-fold'); fold.hidden = !n; fold.textContent = '⤵' + n; fold.title = 'Compacted ' + n + (n === 1 ? ' time' : ' times') + ' this session';
    G('hmeter').className = 'meter ' + lvl + (pct < 1 ? ' zero' : ''); G('hmeter').firstElementChild.style.width = pct + '%';   // U15
  } else { $('ctx').textContent = used ? 'ctx ' + used + (limit ? ' / ' + limit + ' (' + pct + '%)' : '') + (n ? ' · ⤵' + n : '') : ''; $('ctx').className = 'tag ' + lvl; }
  $('meter').className = 'meter ' + lvl; $('meter').firstElementChild.style.width = pct + '%';
  $('ctx-detail').textContent = (used ? fmtTok(used) + (limit ? ' of ' + fmtTok(limit) + ' tokens' : ' tokens') : 'no data yet') + (n ? ' · compacted ' + n + '×' : '');
  $('hint').hidden = !lvl;
  $('hint').textContent = pct >= 90 ? 'Context is nearly full: Compact, or start a New Chat.' : 'Context is getting full: Compact, or start a New Chat, soon.';
}
// R458 (#22): one live chat is shared by every device; a turn another device
// started is named as such instead of a bare "working…"
const mySent = new Set();
const fromOther = id => !!id && !mySent.has(id);
function setBusy(b, other) {
  if (b && other) { $('status').title = 'Another device or tab sent the message being answered; yours will queue behind it'; live('busy on another device…'); }
  else if (b) { $('status').title = 'Tap to show what Aurora is doing'; if ($('live').hidden || liveLabel === 'busy on another device…') live('working…'); } else { live(''); $('status').textContent = 'idle'; $('status').title = 'Idle: tap to wake a sleeping model'; $('status').classList.remove('busy'); }
  $('stop').hidden = !b;
  if (window.AURORA_CHAT) { const g = $('go'); g.title = b ? 'Queue (runs after this turn)' : 'Send'; g.setAttribute('aria-label', g.title); g.classList.toggle('queue', b); $('text').placeholder = b ? 'Queue a message…' : $('text').dataset.ph; }
  else $('go').textContent = b ? 'Queue' : 'Send';   // a message sent while a turn runs waits its turn (R373)
  document.querySelectorAll('.cmd').forEach(x => x.disabled = b);
}
// Session id: short form, full in the tooltip, click copies it.
// R461: the address bar names the open chat (`/?chat=<session id>`), so it can be bookmarked or sent to someone
// who also has access; opening such a link opens that chat
var LINK_CHAT = (new URLSearchParams(location.search).get('chat') || '').trim();
if (!/^[A-Za-z0-9_-]{1,64}$/.test(LINK_CHAT)) LINK_CHAT = '';
function chatInAddress(id) {
  const q = new URLSearchParams(location.search);
  if (id) q.set('chat', id); else q.delete('chat');
  const url = location.pathname + (q.toString() ? '?' + q : '') + location.hash;
  if (url !== location.pathname + location.search + location.hash) history.replaceState(history.state, '', url);
}
function showSession(id, replaying) {
  if (!LINK_CHAT) chatInAddress(id);   // R461: not while a ?chat= link is still being opened
  const e = $('sid'); e.hidden = !id; e.textContent = id ? 'session ' + id.slice(0, 6) : ''; e.dataset.full = id || ''; e.title = id + ' (click to copy)';
  if (!replaying) loadSessions();
}
$('sid').onclick = async () => {
  const f = $('sid').dataset.full; if (!f) return;
  try { await navigator.clipboard.writeText(f); note('session id copied: ' + f); } catch (e) { note('could not copy; the session id is ' + f); }   // R673
};
$('sid').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); $('sid').click(); } };
let viewing_ = 0;
async function openSession(id) {
  const body = $('view-body'); $('view-title').textContent = 'Session ' + id.slice(0, 6) + ' (read only)';
  const rb = $('view-resume'); rb.hidden = id === $('sid').dataset.full; rb.dataset.id = id;
  body.textContent = 'loading…'; if (!$('view').open) $('view').showModal();
  const mine = ++viewing_;   // R669: only the chat opened last fills the window
  try {
    const r = await fetch('/api/sessions/' + encodeURIComponent(id), { headers: hdr() });
    const d = await r.json();
    if (mine !== viewing_) return;
    if (r.ok) mdRender(body, d.markdown); else body.textContent = d.error || 'HTTP ' + r.status;
  } catch (e) { if (mine !== viewing_) return; body.textContent = 'could not load: ' + e; }
  body.classList.add('md'); body.scrollTop = 0;
}
$('view-close').onclick = () => $('view').close();
// R376: Resume makes a past session the live one; the current chat is replaced (it stays in its own log).
$('view-resume').onclick = async () => {
  const id = $('view-resume').dataset.id;
  if (!await askConfirm('Resume session ' + id.slice(0, 6) + '?', 'The current chat is replaced by this session; new messages continue it.', 'Resume')) return;
  if (await post('/api/resume', { id })) { $('view').close(); if (isPhone()) sidebar(false); stick = true; }
};
function showText(title, text) {
  const body = $('view-body'); $('view-title').textContent = title; $('view-resume').hidden = true;
  body.classList.remove('md'); body.replaceChildren(); const pre = document.createElement('pre'); pre.textContent = text; body.append(pre);
  if (!$('view').open) $('view').showModal(); body.scrollTop = 0;
}
async function getJSON(path) { let r; try { r = await fetch(path, { headers: hdr() }); } catch (e) { note('offline: could not load this', true); return null; } const d = await r.json().catch(() => ({})); if (!r.ok) { note(plainError(r, d), true); return null; } return d; }
if (G('diff-btn')) G('diff-btn').onclick = async () => {
  const d = await getJSON('/api/diff'); if (!d) return;
  showText('Last turn: what changed', d.diff ? d.diff + (d.cut ? '\n[… diff cut]' : '') : d.note);
};
if (G('undo-btn')) G('undo-btn').onclick = async () => {
  const p = await getJSON('/api/undo'); if (!p) return;
  if (p.kind === 'none') return note('nothing to undo: no checkpoint for this workspace yet');
  if (p.kind === 'error') return note('undo: ' + (p.paths[0] || 'error'), true);
  const what = p.kind === 'file' ? 'Revert the last change to ' + p.paths[0] + '?' : 'Revert the last change (' + p.paths.length + ' file' + (p.paths.length === 1 ? '' : 's') + ')?';
  if (!await askConfirm('Undo', what, 'Undo', p.diff || p.paths.join('\n'))) return;
  await post('/api/undo');
};
$('sessions').addEventListener('click', e => { const r = e.target.closest('[data-id]'); if (r) openSession(r.dataset.id); });
$('sessions').addEventListener('keydown', e => { const r = e.target.closest('[data-id]'); if (r && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openSession(r.dataset.id); } });
let sessionsSeq = 0;
async function loadSessions() {
  if (window.AURORA_CHAT) return chatList();
  const seq = ++sessionsSeq;
  try {
    const r = await fetch('/api/sessions', { headers: hdr() }); if (!r.ok) return;
    const list = (await r.json()).sessions;
    if (seq !== sessionsSeq) return;   // a newer call is in flight: only its result is drawn
    const box = $('sessions'), rows = [];
    if (!list.length) { const e = document.createElement('span'); e.className = 'sec'; e.textContent = 'none yet'; box.replaceChildren(e); return; }
    for (const x of list) {
      const row = document.createElement('div'), c = document.createElement('code'), f = document.createElement('span');
      if (x.current) row.className = 'cur';
      c.textContent = x.short; row.title = x.id + '  ' + x.when; f.className = 'first'; f.textContent = x.first || '(empty)';
      row.setAttribute('role', 'button'); row.tabIndex = 0; row.dataset.id = x.id; row.title += '  (tap to read)';
      row.append(c, f); rows.push(row);
    }
    box.replaceChildren(...rows);
  } catch (e) {}
}

const AP_TITLES = { run_command: 'Run this command?', write_file: 'Write this file?', edit_file: 'Change this file?' };
function showApproval(ev) {
  pendingApproval = ev.approval;
  $('ap-title').textContent = AP_TITLES[ev.tool] || 'Allow ' + ev.tool + '?';   // R677: a question, not a tool name
  const a = ev.args || {}, only = ev.tool === 'run_command' && Object.keys(a).join() === 'command';
  const args = only ? plainValue(a.command) : Object.entries(a).map(([k, v]) => k + ': ' + plainValue(v)).join('\n');
  if (G('ap-args')) {   // R392 U9: what runs comes first; the diff is folded under "Show diff"
    G('ap-args').textContent = args || '(no arguments)';
    G('ap-diff').hidden = !ev.diff; G('ap-diff').open = false; $('ap-body').textContent = ev.diff || '';
  } else $('ap-body').textContent = (ev.diff ? ev.diff + '\n\n' : '') + args;
  clearInterval(apTimer); const left = G('ap-left');
  if (left && ev.timeout) {   // R418 (F3): the server denies on its own when nobody answers; say when
    const end = live_(ev) ? Date.now() + ev.timeout * 1000 : (ev.t + ev.timeout) * 1000;   // R683: a device clock that is off no longer shifts it
    const tick = () => { const s = Math.max(0, Math.round((end - Date.now()) / 1000)); left.textContent = 'Denied automatically in ' + Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
    tick(); apTimer = setInterval(tick, 1000); left.hidden = false;
  }
  approveButtons(false);
  if (!$('approve').open) $('approve').showModal();
  if (G('ap-deny')) G('ap-deny').focus();
}
let apTimer = 0;
function closeApproval(id) { if (id === pendingApproval) { pendingApproval = null; clearInterval(apTimer); if ($('approve').open) $('approve').close(); } }
$('approve').addEventListener('cancel', e => e.preventDefault());   // Esc must not leave it half-answered
function approveButtons(off) { $('approve').querySelectorAll('[data-a]').forEach(b => { b.disabled = off; }); }
$('approve').querySelectorAll('[data-a]').forEach(b => b.onclick = async () => {   // R683: one answer per question
  const id = pendingApproval; approveButtons(true);
  if (!await post('/api/approve', { id, answer: b.dataset.a }) && id === pendingApproval) approveButtons(false);
});

// R619: a message that will not fit is stopped before it is sent, with the ways out beside it
let sendAnyway = false;
const fitTokens = () => Math.ceil(($('text').value.length + fileChips.reduce((n, f) => n + (f.text || '').length, 0)) / 4);
$('send').addEventListener('submit', e => {
  const old = document.getElementById('nofit'); if (old) old.remove();
  const { used = 0, limit = 0 } = lastCtx, need = fitTokens() + skillTokens(skillsOn.filter(x => x.sent === false)), before = used;
  if (sendAnyway || !limit || !$('text').value.trim() || $('go').classList.contains('queue') || before + need <= limit * .95) { sendAnyway = false; return; }
  e.preventDefault(); e.stopImmediatePropagation();
  const d = document.createElement('div'); d.id = 'nofit'; d.setAttribute('role', 'alert');
  const p = document.createElement('span'); p.className = 'grow';
  p.textContent = "This won't fit: the chat holds " + fmtTok(before) + ' of ' + fmtTok(limit) + ' tokens and your message needs about ' + fmtTok(need) + '.';
  const b = (t, f) => { const x = document.createElement('button'); x.type = 'button'; x.className = 'btn'; x.textContent = t; x.onclick = () => { d.remove(); f(); }; return x; };
  d.append(p, b('Compact', compactChat),
    b('New chat', async () => { if (await askClear()) { await post('/api/command', { name: 'clear' }); refreshModel(); } }),
    b('Send anyway', () => { sendAnyway = true; $('send').requestSubmit(); }));
  $('send').before(d); scroll();
}, true);
// R618: skills switched on for this chat
let skillRows = [], skillsOn = [];   // skillRows: every note; skillsOn: those loaded into this chat
const skillTokens = on => (on || skillsOn).reduce((n, s) => n + ((skillRows.find(r => r.id === s.id) || s).tokens || 0), 0);
// R627/R632: two icons beside Commands, Skills and Notes; the list of each is a popup above it
const CTX_KINDS = [
  { name: 'Skills', one: 'skill', box: 'skills', btn: 'skills-btn', n: 'skills-n', list: 'skills-list' },
  { name: 'Notes', one: 'note', box: 'cnotes', btn: 'cnotes-btn', n: 'cnotes-n', list: 'cnotes-list' },
];
let skillsSeen = '', skillsAt = 0;
async function paintSkills(s) {
  if (!G('skills')) return;
  try {
    const polled = !!s;
    if (!s) { const r = await fetch('/api/state', { headers: hdr() }); if (!r.ok) return; s = await r.json(); }
    const on_ = JSON.stringify([s.session_id, s.skills || []]), open = CTX_KINDS.some(k => G(k.list) && !G(k.list).hidden);
    if (polled && !open && on_ === skillsSeen && Date.now() - skillsAt < 60000) return;   // R683: the notes list once a minute while nothing changes
    const r = await fetch('/api/notes', { headers: hdr() }); if (!r.ok) return;
    skillRows = (await r.json()).notes || []; skillsSeen = on_; skillsAt = Date.now();
  } catch (e) { return; }
  skillsOn = s.skills || []; noteChips = skillsOn.filter(x => x.sent === false); paintChips();
  const on = new Set(skillsOn.map(x => x.id)), gone = skillsOn.filter(x => !skillRows.some(n => n.id === x.id)).map(x => ({ ...x, gone: true }));
  paintCtxKind(CTX_KINDS[0], skillRows.filter(n => n.type === 'skills'), on);
  paintCtxKind(CTX_KINDS[1], [...skillRows.filter(n => n.type !== 'skills' && (n.preview || on.has(n.id))), ...gone], on);   // an empty note has nothing to give
}
function paintCtxKind(kind, rows, on) {
  const box = G(kind.box), btn = G(kind.btn), list = G(kind.list), mine = rows.filter(x => on.has(x.id)), n = mine.length, sum = skillTokens(mine), sent = new Set(skillsOn.filter(x => x.sent).map(x => x.id)), next = mine.filter(x => !sent.has(x.id)).length;
  box.hidden = !rows.length; if (!rows.length) { box.dataset.sig = ''; ctxOpen(kind, false); return; }
  const sig = JSON.stringify([rows.map(x => [x.id, x.title, x.summary, x.type, x.tokens, x.default, x.gone]), [...on], skillsOn.map(x => !!x.sent)]);   // unchanged: no repaint, the focus stays
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const badge = G(kind.n); badge.hidden = !n; badge.textContent = n; badge.classList.toggle('next', !!next);
  btn.title = kind.name + ' for this chat' + (n ? ': ' + n + ' on, about ' + fmtTok(sum) + ' tokens' + (next ? ', ' + next + ' with your next message' : '') : ''); btn.setAttribute('aria-label', kind.name + ' for this chat' + (n ? ' (' + n + ' on)' : ''));
  list.replaceChildren(); const h = document.createElement('b'); h.className = 'cap'; h.textContent = kind.name; list.append(h);
  for (const x of rows) {
    const row = document.createElement('div'); row.className = 'skill';
    const l = document.createElement('label'), c = document.createElement('input'), t = document.createElement('span'), k = document.createElement('small');
    c.type = 'checkbox'; c.setAttribute('role', 'switch'); c.checked = on.has(x.id); c.disabled = sent.has(x.id); t.className = 'grow'; t.textContent = x.title || 'Untitled';
    if (x.summary) { const d = document.createElement('small'); d.className = 'sum'; d.textContent = x.summary; t.append(d); }
    k.textContent = fmtTok(x.tokens || 0) + (x.tokens === 1 ? ' token' : ' tokens') + (x.gone ? ' · deleted' : x.default ? ' · on in new chats' : x.type === 'work' ? ' · Work' : x.type === 'personal' ? ' · Personal' : ''); t.append(k);
    if (c.checked) { const st = document.createElement('small'); st.className = 'ctxst'; st.textContent = sent.has(x.id) ? '✓ In this chat' : 'Goes with next message'; t.append(st); }
    c.onchange = async () => { c.disabled = true; if (!await post('/api/skills', { id: x.id, on: c.checked })) c.checked = !c.checked; c.disabled = false; };
    l.append(c, t); row.append(l);
    if (!x.gone) {   // R629: read it before switching it on
      const v = document.createElement('button'); v.type = 'button'; v.className = 'ib'; v.title = 'Read this ' + kind.one; v.setAttribute('aria-label', 'Read ' + (x.title || 'Untitled'));
      v.append(icon('M9 6l6 6-6 6')); v.onclick = () => { ctxOpen(kind, false); window.openSkill(x, () => { ctxOpen(kind, true); paintSkills(); }); }; row.append(v);
    }
    list.append(row);
  }
  const total = document.createElement('small'); total.className = 'skill-total';
  total.textContent = n ? 'On: about ' + fmtTok(sum) + (sum === 1 ? ' token' : ' tokens') : 'Switch one on to send it with your next message'; list.append(total);
  if (!list.hidden) place(list, btn);
}
function ctxOpen(kind, o) {
  const list = G(kind.list), btn = G(kind.btn); if (!list) return;
  list.hidden = !o; btn.setAttribute('aria-expanded', String(o)); if (o) place(list, btn);
}
function skillsOpen() { CTX_KINDS.forEach(k => ctxOpen(k, false)); }
for (const kind of CTX_KINDS) if (G(kind.btn)) {
  const list = G(kind.list), btn = G(kind.btn);
  btn.onclick = () => { const o = list.hidden; ctxOpen(kind, o); if (o) paintSkills(); };
  document.addEventListener('click', e => { if (!list.hidden && e.target.isConnected && !list.contains(e.target) && !btn.contains(e.target)) ctxOpen(kind, false); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !list.hidden) { ctxOpen(kind, false); btn.focus(); } });
  addEventListener('resize', () => { if (!list.hidden) place(list, btn); });
}
let sending = false;   // R636: a second Enter while the first is on its way does not send the message twice
$('send').onsubmit = async e => {
  e.preventDefault();
  if (sending) return;
  sending = true;
  try { await submitMessage(); } finally { sending = false; }
};
async function submitMessage() {
  if (attachWait) { const w = attachWait; attachWait = null; await w; }
  if (uploading) { const failed = uploadFails; while (uploading) await uploads; if (uploadFails !== failed) return; }   // R683: a failed file: nothing is sent without it
  const t = $('text').value.trim(); if (!t && !attached.length && !fileChips.length) return;
  if (editMode && (attached.length || fileChips.length)) { note('an edited message keeps its own attachments: remove the new ones, or cancel the edit and send them as a new message', true); return; }   // R669
  if (editMode) { if (await post('/api/retry', { text: t, temperature: pageTemperature() })) endEdit(); return; }
  const sentFiles = fileChips.slice();
  const item = { id: newId(), text: t, images: attached.map(f => f.data_url), image_paths: attached.map(f => f.path).filter(Boolean), files: fileChips.map(f => (f.path ? { name: f.name, text: f.text, path: f.path } : { name: f.name, text: f.text })) };
  const res = outbox.length ? 'net' : await sendNow(item);   // R396: never jump ahead of messages already waiting
  if (res === 'busy') return;                                // the queue is full: the text stays, as before
  if (res === 'net' && !toOutbox(item)) return;              // too big to keep: the text stays in the box
  if (res !== 'refused') {   // R396: clear only what was sent; text typed while the request was out stays
    if ($('text').value.trim() === t) { $('text').value = ''; $('text').style.height = ''; }
    const sent = new Set(item.images); attached = attached.filter(f => !sent.has(f.data_url));
    fileChips = fileChips.filter(f => !sentFiles.includes(f)); paintChips(); saveDraft();
  }
  if (res === 'net') flushOutbox();   // busy comes from the user/queued event: a turn that fails at once has sent done before this answer
}
// Attachments (R381): the paperclip, a file picker and drops on the message bar upload each file to /api/attach; the server returns
// text (appended to the draft as a fenced block) or a picture (kept as a chip and sent with the message, vision models only).
const ATT_MAX_IMAGES = 4;
const ATT_ACCEPT = '.pdf,.docx,.xlsx,.pptx,.odt,.ods,.odp,.rtf,.html,.htm,.txt,.md,.csv,.tsv,.json,.xml,.yaml,.yml,.log,.py,.js,.ts,.swift,.sh,.c,.h,.cpp,.java,.go,.rs,.sql,.toml,.ini,.png,.jpg,.jpeg,.gif,.webp,.mp3,.m4a,.aac,.wav,.flac,.ogg,.oga,.opus,.wma,.aiff,.aif,.mp4,.m4v,.mov,.webm,.mkv,.avi';   // R420: audio/video are stored, not read
let attached = [];   // pictures waiting to be sent: {name, data_url}
let noteChips = [];  // R634: notes switched on that go with the next message (from the server)
let fileChips = [];  // R405: files whose text goes to the model raw with the next message: {name, text}
const FILE_MAX = 10;
const dropbar = $('send');
const chips = document.createElement('div'); chips.id = 'chips'; chips.hidden = true; dropbar.prepend(chips);
const picker = document.createElement('input'); picker.type = 'file'; picker.multiple = true; picker.accept = ATT_ACCEPT; picker.hidden = true; dropbar.append(picker);
const clip = document.createElement('button'); clip.type = 'button'; clip.id = 'attach'; clip.className = 'ib';   // the composer's round 36 px icon buttons
clip.title = 'Attach files (or drop them here)'; clip.setAttribute('aria-label', 'Attach files');   // R657: the comment above had swallowed this line
clip.append(new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5l-8.6 8.6a5 5 0 01-7.1-7.1l8.9-8.9a3.3 3.3 0 014.7 4.7l-8.9 8.9a1.7 1.7 0 01-2.4-2.4l8-8"/></svg>', 'image/svg+xml').documentElement);
$('go').before(clip);
const css = document.createElement('style');
css.textContent = 'form#send.dropping{outline:2px dashed currentColor;outline-offset:-2px}#chips{display:flex;flex-wrap:wrap;gap:6px;padding:0 0 6px}#chips .chip{display:inline-flex;align-items:center;gap:6px;max-width:100%;border:1px solid var(--line,#8884);border-radius:999px;padding:2px 4px 2px 8px;font-size:12px}#chips .chip img{width:22px;height:22px;object-fit:cover;border-radius:4px}#chips .chip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:160px}#chips .chip.open{cursor:pointer}#chips .chip.open:hover{background:var(--hover,#8882)}#chips .chip b{font-weight:normal}#chips .chip button{border:0;background:none;color:inherit;cursor:pointer;font-size:14px;line-height:1;padding:2px 6px}#attach{cursor:pointer}';
document.head.append(css);
function paintChips() {
  chips.hidden = !attached.length && !noteChips.length && !fileChips.length; chips.replaceChildren();
  fileChips.forEach((f, k) => {
    const c = document.createElement('div'); c.className = 'chip file';
    c.title = f.media ? 'Preview ' + f.name + ' — stored unchanged; Aurora gets its path, not its content' : 'Preview ' + f.name + ' — ' + f.text.length.toLocaleString('en') + ' characters, sent to Aurora as is' + (f.cut ? ' (only the first part: too long)' : '');
    const ic = document.createElement('b'); ic.textContent = fileType(f.name).icon; ic.setAttribute('aria-hidden', 'true');   // R414
    const nm = document.createElement('span'); nm.textContent = f.name;
    if (f.path) openChip(c, nm, f);
    const x = document.createElement('button'); x.type = 'button'; x.textContent = '×'; x.title = 'Remove'; x.setAttribute('aria-label', 'Remove file ' + f.name);
    x.onclick = () => { fileChips.splice(k, 1); paintChips(); };
    c.append(ic, nm, x); chips.append(c);
  });
  noteChips.forEach(n => {
    const c = document.createElement('div'); c.className = 'chip note'; c.title = 'Goes with your next message, once';
    const ic = document.createElement('b'); ic.textContent = '📝'; ic.setAttribute('aria-hidden', 'true');
    const nm = document.createElement('span'); nm.textContent = n.title || 'Untitled';
    const x = document.createElement('button'); x.type = 'button'; x.textContent = '×'; x.title = 'Remove'; x.setAttribute('aria-label', 'Remove note ' + (n.title || 'Untitled'));
    x.onclick = async () => { x.disabled = true; await post('/api/skills', { id: n.id, on: false }); paintSkills(); };
    c.append(ic, nm, x); chips.append(c);
  });
  attached.forEach((f, k) => {
    const c = document.createElement('div'); c.className = 'chip';
    const im = document.createElement('img'); im.src = f.data_url; im.alt = '';
    const nm = document.createElement('span'); nm.textContent = f.name;
    if (f.path) { c.title = 'Preview ' + f.name; openChip(c, nm, f); }
    const x = document.createElement('button'); x.type = 'button'; x.textContent = '×'; x.title = 'Remove'; x.setAttribute('aria-label', 'Remove picture ' + f.name); x.onclick = () => { attached.splice(k, 1); paintChips(); };
    c.append(im, nm, x); chips.append(c);
  });
}
function openChip(c, name, f) {   // R683: the preview opens from the keyboard too
  c.classList.add('open'); name.tabIndex = 0; name.setAttribute('role', 'button'); name.setAttribute('aria-label', 'Preview ' + f.name);
  name.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); c.click(); } };
  c.onclick = e => { if (!e.target.closest('button')) previewFile('input', f.path.split('/').pop()); };
}
let attachWait = null;   // a # pick still on its way: Send waits for it
async function attachNote(id) {   // R401/R634: turns the note's switch on
  if (skillsOn.some(x => x.id === id && x.sent)) { note('that note is already in this chat'); return true; }
  attachWait = post('/api/skills', { id, on: true }); const ok = await attachWait; if (ok) paintSkills(); return !!ok;
}
let uploads = Promise.resolve(), uploading = 0, uploadFails = 0;
function attachFiles(files) {
  uploading++;
  const p = readFiles(files).catch(() => { uploadFails++; }).finally(() => { uploading--; });
  uploads = Promise.all([uploads, p]); return p;
}
async function readFiles(files) {
  const t = $('text');
  for (const f of files) {
    // R693: the server refuses these without reading them, which a browser reports as a broken connection
    const max = /\.(mp3|m4a|aac|wav|flac|ogg|oga|opus|wma|aiff?|mp4|m4v|mov|webm|mkv|avi)$/i.test(f.name) ? 200 : 20;
    if (!f.size || f.size > max * 1e6) { uploadFails++; note(f.name + ': send 1 byte to ' + max + ' MB', true); continue; }
    const reading = add('msg note', 'reading ' + f.name + ' …');
    const r = await fetch('/api/attach', { method: 'POST', headers: { 'Authorization': 'Bearer ' + getToken(), 'X-Filename': encodeURIComponent(f.name) }, body: f }).catch(() => ({ ok: false, status: 0, json: async () => ({}) }));
    const d = await r.json().catch(() => ({}));
    reading.remove();   // R392 (bug 6): exactly this note, never a message that arrived meanwhile
    if (!r.ok) { uploadFails++; note(d.error || (r.status ? f.name + ': HTTP ' + r.status : 'offline: ' + f.name + ' was not attached'), true); continue; }
    if (d.kind === 'image') {
      if (attached.length >= ATT_MAX_IMAGES) { note('at most ' + ATT_MAX_IMAGES + ' pictures per message', true); continue; }
      attached.push({ name: d.name, data_url: d.data_url, path: d.path }); paintChips();
    } else {
      // R405: kept as a chip; its text goes to the model raw in front of the message, never into the box
      if (fileChips.length >= FILE_MAX) { note('at most ' + FILE_MAX + ' files per message', true); continue; }
      fileChips.push({ name: d.name, text: d.text, cut: !!d.cut, path: d.path, media: d.media }); paintChips();
      if (d.cut) note(d.name + ': only the first part was read (too long)');
    }
  }
  t.dispatchEvent(new Event('input')); t.focus();
}
clip.onclick = () => picker.click();
picker.onchange = () => { const fs = [...picker.files]; picker.value = ''; attachFiles(fs); };
['dragenter', 'dragover'].forEach(n => dropbar.addEventListener(n, e => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) { e.preventDefault(); dropbar.classList.add('dropping'); } }));
['dragleave', 'drop'].forEach(n => dropbar.addEventListener(n, () => dropbar.classList.remove('dropping')));
dropbar.addEventListener('drop', e => { if (!e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return; e.preventDefault(); e.stopPropagation(); attachFiles([...e.dataTransfer.files]); });   // R669: dragged text still lands in the box
// R405/R407: files dropped on the chat column (not the sidebar or a dialog) attach, with an overlay while they are over it;
// a drop anywhere else does nothing (the browser must not open the file either)
{ const zone = document.querySelector('.main') || document.body;
  const ov = document.createElement('div'); ov.id = 'dropall'; ov.hidden = true; ov.textContent = 'Drop files to attach';
  zone.append(ov); let depth = 0;
  const has = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  const off = () => { depth = 0; ov.hidden = true; };
  zone.addEventListener('dragenter', e => { if (!has(e) || document.querySelector('dialog[open]')) return; e.preventDefault(); depth++; ov.hidden = false; });
  zone.addEventListener('dragover', e => { if (has(e) && !ov.hidden) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
  zone.addEventListener('dragleave', e => { if (has(e) && --depth <= 0) off(); });
  zone.addEventListener('drop', () => setTimeout(off), true);   // R409: capture, so a drop the message bar handles still hides the overlay
  zone.addEventListener('drop', e => { if (!has(e) || ov.hidden) return; e.preventDefault(); e.stopPropagation(); off(); attachFiles([...e.dataTransfer.files]); });
  addEventListener('dragover', e => { if (has(e) && !zone.contains(e.target)) { e.preventDefault(); e.dataTransfer.dropEffect = 'none'; } });
  addEventListener('drop', e => { if (has(e)) { e.preventDefault(); off(); } });
  if (getComputedStyle(zone).position === 'static') zone.style.position = 'relative';
  const st = document.createElement('style');
  st.textContent = '#dropall{position:absolute;inset:8px;z-index:50;display:flex;align-items:center;justify-content:center;border:2px dashed var(--accent,var(--link,#36c));border-radius:16px;background:color-mix(in srgb,var(--bg,#fff) 85%,transparent);font-size:18px;font-weight:600;color:var(--fg);pointer-events:none}#dropall[hidden]{display:none}';
  document.head.append(st); }
// Enter: v1 sends on Ctrl/Cmd+Enter. v2 (AURORA_ENTER_SENDS) works like the terminal: Enter sends, Shift+Enter or Alt/Option+Enter
// is a new line; on a touch-only device Enter stays a new line (no Shift key there, the Send button sends).
$('text').addEventListener('keydown', e => {
  if (e.key !== 'Enter' || e.isComposing) return;
  if (!window.AURORA_ENTER_SENDS) { if (e.ctrlKey || e.metaKey) $('send').requestSubmit(); return; }
  if (e.shiftKey) return;
  if (e.altKey) {
    e.preventDefault(); const t = e.target; t.setRangeText('\n', t.selectionStart, t.selectionEnd, 'end'); t.dispatchEvent(new Event('input')); return;
  }
  if (matchMedia('(pointer:coarse)').matches && !matchMedia('(pointer:fine)').matches) return;
  e.preventDefault(); if (!$('go').disabled) $('send').requestSubmit();
});
$('text').addEventListener('input', () => { const t = $('text'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, innerHeight * .4) + 'px'; });
$('stop').onclick = () => post('/api/stop');
const askClear = () => askConfirm('Start a new chat?', 'This chat stays in the list; the next message starts fresh.', 'New chat');
const askCompact = () => askConfirm('Compact this chat?', 'The model replaces the conversation it remembers with a summary. What is on screen stays. This cannot be undone.', 'Compact');   // R648
async function compactChat(asked) { if (asked !== true && !await askCompact()) return; setBusy(true); if (!await post('/api/command', { name: 'compact' })) setBusy(false); }
function askConfirm(title, text, yes, pre) { return new Promise(res => {
  const d = $('confirm'), done = v => { d.close(); res(v); };
  $('cf-title').textContent = title; $('cf-text').textContent = text; $('cf-yes').textContent = yes;
  $('cf-pre').hidden = !pre; $('cf-pre').textContent = pre || '';
  $('cf-yes').className = 'btn ' + (/^(Delete|Discard|Revert)/.test(yes) ? 'danger' : 'primary');   // R681
  $('cf-yes').onclick = () => done(true); $('cf-no').onclick = () => done(false);
  d.oncancel = () => res(false);
  d.showModal();
}); }
document.querySelectorAll('.cmd[data-cmd]').forEach(b => b.onclick = async () => {
  if (b.dataset.cmd === 'clear' && !await askClear()) return;
  if (b.dataset.cmd === 'compact') return compactChat();
  const ok = await post('/api/command', { name: b.dataset.cmd });
  refreshModel();
});

// Sidebar sections fold on a tap; the state is remembered per section (the token box starts folded).
const folds = (() => { try { return JSON.parse(localStorage.getItem('aurora_web_folds') || '{}'); } catch { return {}; } })();
function fold(sec, open) {
  sec.classList.toggle('folded', !open); sec.querySelector('h2.cap').setAttribute('aria-expanded', String(open));
}
document.querySelectorAll('aside section[data-fold]').forEach(sec => {
  const k = sec.dataset.fold; fold(sec, k in folds ? folds[k] : !sec.hasAttribute('data-folded-by-default'));
  const h = sec.querySelector('h2.cap'), flip = () => { const o = sec.classList.contains('folded'); fold(sec, o); folds[k] = o; try { localStorage.setItem('aurora_web_folds', JSON.stringify(folds)); } catch {} };
  h.onclick = flip; h.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); } };
});
// Sidebar: open on a desktop, closed on a phone until asked; the choice is remembered.
function sidebar(open) {
  document.body.classList.toggle('sb-closed', !open);
  $('sb-toggle').setAttribute('aria-expanded', String(open));
  localStorage.setItem(SB_KEY, open ? '1' : '0');
  syncLayer();
}
// R451: the remembered state is applied with the slide switched off, so a phone's closed sidebar is closed from the first paint
// (it used to start open and slide shut on every load, and a click during that slide missed its target)
document.body.classList.add('sb-init');
{ const v = localStorage.getItem(SB_KEY); sidebar(v === null ? (window.AURORA_SB_OPEN ?? innerWidth > 768) : v === '1'); }
requestAnimationFrame(() => requestAnimationFrame(() => document.body.classList.remove('sb-init')));
$('sb-toggle').onclick = () => sidebar(document.body.classList.contains('sb-closed'));

// "New chat on open" (on by default): a fresh page starts a fresh conversation; off, it continues the last chat (R388). Skipped while a turn is running.
$('clear-open').checked = localStorage.getItem('aurora_web_clear_open') !== '0';
$('clear-open').onchange = e => localStorage.setItem('aurora_web_clear_open', e.target.checked ? '1' : '0');

// R388: "New chat on open" off → open on the most recent chat. A chat already in progress on the server (a page reload) is kept as it is.
async function continueLast() {
  try {
    const r = await fetch('/api/sessions?limit=30', { headers: hdr() });
    if (!r.ok) return;
    const rows = (await r.json()).sessions || [];
    if (rows.some(x => x.current && x.prompts > 0)) return;
    const last = rows.find(x => !x.current && x.prompts > 0);
    if (last) await post('/api/resume', { id: last.id });
  } catch (e) {}
}

async function stream() {
  for (let wait = 1000; ; wait = Math.min(wait * 2, 15000)) {
    if (!started) await refreshModel(true);   // R692: the server could not be asked when the page opened
    const ac = new AbortController();
    try {
      const r = await fetch('/api/stream?after=' + lastId + (bootId ? '&boot=' + encodeURIComponent(bootId) : ''), { headers: hdr(), signal: ac.signal });
      if (r.status === 401) { clearOfflineData(); if (window.openSettings) { note('this server needs the token — paste it in Settings and press Save', true); window.openSettings('token'); } else { note('this server needs the token — paste it in the sidebar and press Save', true); sidebar(true); fold(document.querySelector('[data-fold=token]'), true); } return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const rd = r.body.getReader(), dec = new TextDecoder(); let buf = '';
      wait = 1000; netState('ok'); flushOutbox(); log.querySelectorAll('.offline-copy').forEach(e => e.remove());
      for (;;) {
        // R396: the server sends a heartbeat every 15 s; silence for 40 s is a dead link (a phone that slept), not a quiet one
        const { done, value } = await Promise.race([rd.read(), new Promise((_, no) => { stallT = setTimeout(() => no(new Error('stalled')), 40000); })])
          .finally(() => clearTimeout(stallT));
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
          if (chunk.startsWith('data: ')) { const ev = JSON.parse(chunk.slice(6)); if (ev.type === 'restart') { log.textContent = ''; forgetChat(); endEdit(); closeApproval(pendingApproval); setBusy(false); bootId = ev.boot || bootId; replayUntil = ev.last || 0; /* R669: the new log's ids, not the old one's */ } lastId = ev.id; handle(ev); }
        }
      }
    } catch (e) { /* reconnect with the last id: nothing is lost, nothing repeats */ }
    finally { ac.abort(); }   // R683: a dead or stalled connection is closed, not left open beside the new one
    netState(navigator.onLine === false ? 'offline' : 'reconnecting');
    if (!lastId) showChatCopy();
    await nap(wait);   // R396: cut short when the device comes back online or the page is shown again
  }
}
// R460: a page opened as `/?note=<id>` (Notes › Copy link) loads that note into a chat at once, before any message;
// R462: `/?note=<id>,<id>,…` loads several (at most 5), in that order
var LINK_NOTE = (new URLSearchParams(location.search).get('note') || '').trim().slice(0, 80);
function askChoice(title, text, yes, no, pre) { return new Promise(res => {   // like askConfirm, with two answers; Esc = neither
  const d = $('confirm'), nb = $('cf-no'), was = nb.textContent, done = v => { nb.textContent = was; d.close(); res(v); };
  $('cf-title').textContent = title; $('cf-text').textContent = text; $('cf-yes').textContent = yes; nb.textContent = no; $('cf-yes').className = 'btn primary';
  $('cf-pre').hidden = !pre; $('cf-pre').textContent = pre || '';
  $('cf-yes').onclick = () => done(true); nb.onclick = () => done(false);
  d.oncancel = () => { nb.textContent = was; res(null); };
  d.showModal(); if (pre) $('cf-yes').focus();   // R668: Enter on a share link keeps it
}); }
async function openLinkNote(empty, busy) {
  const id = LINK_NOTE; LINK_NOTE = '';
  const q = new URLSearchParams(location.search); q.delete('note');   // a reload must not load it again
  history.replaceState(history.state, '', location.pathname + (q.toString() ? '?' + q : '') + location.hash);
  const ids = [...new Set(id.split(',').map(x => x.trim()).filter(Boolean))].slice(0, 5);
  if (!ids.length || !ids.every(x => /^[0-9a-f]{12}$/.test(x))) { note('this link names no note: use Notes › Copy link for a note\'s link', true); return; }
  if (busy) { note('Aurora is busy: open the note link again when the reply has finished', true); return; }
  const found = [];
  for (const x of ids) { try { const r = await fetch('/api/notes/' + x, { headers: hdr() }); if (r.ok) found.push(await r.json()); else note('a note in this link no longer exists', true); } catch (e) {} }
  if (!found.length) return;
  let fresh = false;
  if (!empty) {
    const what = found.length === 1 ? '\u201c' + (found[0].title || 'Untitled') + '\u201d' : found.length + ' notes';
    const c = await askChoice('Load ' + what, 'Start a new chat with ' + (found.length === 1 ? 'this note' : 'these notes') + ' as context, or add ' + (found.length === 1 ? 'it' : 'them') + ' to the chat that is open now?', 'New chat', 'Add to this chat');
    if (c === null) return;
    fresh = c;
  }
  for (let k = 0; k < found.length; k++) if (!(await post('/api/load-note', { id: found[k].id, new_chat: fresh && k === 0 }))) break;
}
let ctxFile = '', bootId = '';
if (G('load-ctx')) G('load-ctx').onclick = () => { const t = $('text'); t.value = 'load ' + ctxFile; t.focus(); t.dispatchEvent(new Event('input')); };
function autoShow(on) { $('auto-on').checked = on; $('auto-tag').classList.toggle('on', on); }
$('auto-on').onchange = async e => { if (!await post('/api/auto', { on: e.target.checked })) refreshModel(); autoShow(e.target.checked); };
// The server caches "what is loaded" for up to 2 minutes, so this is a recent view, not a live probe.
let started = false;   // R692: the page has done what it does when it opens
async function refreshModel(first) {
  try {
    const r = await fetch('/api/state', { headers: hdr() });
    if (!r.ok) return;
    const s = await r.json(), m = $('model'), live = s.context && s.context.live_model;
    const where = s.provider && s.provider !== 'local' ? s.provider + ' · ' : '';   // R387: which machine's server, when it is not this one
    // R392 U8: a dot carries the state, the name gets the room (● loaded, ○ asleep: it wakes on send)
    if (s.model && s.model !== 'local') { m.textContent = '● ' + s.model; m.title = 'model: ' + s.model + ' (tap to choose)'; m.className = 'tag ok'; }
    else {
      m.textContent = s.loaded ? '● ' + where + live.split('/').pop() : '○ ' + where + 'asleep';
      m.title = (s.loaded ? 'loaded: ' + live : 'no model loaded: it wakes on send') + ' (tap to choose)';
      m.className = 'tag' + (s.loaded ? ' ok' : '');   // R677: asleep is normal, not an error
    }
    planShow(!!s.plan_mode); paintSkills(first ? null : s);
    if (G('mic')) G('mic').hidden = !(s.stt && window.MediaRecorder && navigator.mediaDevices);
    const vc = document.getElementById('ver-code'); if (vc) vc.textContent = s.version || '?';
    ctx(s.context); autoShow(s.auto_approve); ctxFile = s.context_file || ''; if (G('load-ctx')) G('load-ctx').disabled = !ctxFile;
    if (first) {
      started = true; bootId = s.boot || ''; replayUntil = s.last_event || 0;
      // R392 (bug 9): "New chat on open" never wipes a chat another device has open or used in the last 10 minutes
      const inUse = s.streams > 0 || (s.idle_s != null && s.idle_s < 600);
      let cleared = false;
      if (LINK_CHAT) {   // R461: a chat link opens that chat, instead of New chat on open / continuing the last one
        const want = LINK_CHAT; let at = s.session_id;
        if (s.session_id !== want && !s.busy) { if (await post('/api/resume', { id: want })) { at = want; stick = true; } else note('could not open the chat in this link', true); }
        else if (s.session_id !== want) note('Aurora is busy: open the chat link again when the reply has finished', true);
        LINK_CHAT = ''; chatInAddress(at);
      }
      else if (!s.busy && $('clear-open').checked && !inUse) cleared = !!(await post('/api/command', { name: 'clear' }));
      else if (!s.busy && $('clear-open').checked) note('continuing the chat in use on another device (New chat on open skipped)');
      else if (!s.busy) await continueLast();
      setBusy(s.busy, s.busy && fromOther(s.busy_client));
      if (LINK_NOTE) await openLinkNote(cleared || !!s.chat_empty, s.busy);   // R460
    }
  } catch (e) {}
}
setInterval(() => { if (!document.hidden) refreshModel(); }, 10000);   // R392 (P6): a hidden tab does not poll
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshModel(); });
function planShow(on) { const c = G('plan-on'), t = G('plan-tag'); if (c) c.checked = on; if (t) t.hidden = !on; const x = $('text'); if (window.AURORA_CHAT && x) { x.dataset.ph = on ? 'Plan mode: describe the task' : 'Send a message'; if (!$('go').classList.contains('queue')) x.placeholder = x.dataset.ph; } }
if (G('plan-on')) G('plan-on').onchange = async e => { if (!await post('/api/plan', { on: e.target.checked })) refreshModel(); };
// R392: cost and usage for this chat, and the budget caps (the terminal's /cost and /budget). Also what a tap on the context pill opens.
async function openUsage() {
  const u = await getJSON('/api/usage'); if (!u) return;
  const body = $('view-body'); $('view-title').textContent = 'Usage and cost'; $('view-resume').hidden = true;
  body.classList.remove('md'); body.replaceChildren();
  const p = document.createElement('p'); p.className = 'sec'; p.textContent = 'Context: ' + $('ctx-detail').textContent; body.append(p);
  const money = v => v == null ? '–' : '$' + v.toFixed(v < 1 ? 4 : 2);
  const t = document.createElement('table'); t.className = 'usage';
  const hr = document.createElement('tr'); ['Model', 'Turns', 'In', 'Out', 'Cost'].forEach(h => { const th = document.createElement('th'); th.textContent = h; hr.append(th); }); t.append(hr);
  for (const r of u.models) { const tr = document.createElement('tr'); [r.model, r.turns, fmtTok(r.input), fmtTok(r.output), money(r.cost)].forEach(v => { const td = document.createElement('td'); td.textContent = v; tr.append(td); }); t.append(tr); }
  if (!u.models.length) { const tr = document.createElement('tr'), td = document.createElement('td'); td.colSpan = 5; td.textContent = 'No turns in this chat yet.'; tr.append(td); t.append(tr); }
  body.append(t);
  const tot = document.createElement('p'); tot.className = 'sec'; tot.style.marginTop = '8px'; tot.textContent = 'This chat: ' + money(u.session_cost) + (u.today != null ? ' · today: ' + money(u.today) : ''); body.append(tot);
  const b = document.createElement('div'); b.className = 'budget';
  for (const [which, label, val] of [['session', 'Chat budget $', u.session_budget], ['daily', 'Daily budget $', u.daily_budget]]) {
    const l = document.createElement('label'); l.textContent = label; const i = document.createElement('input'); i.type = 'number'; i.min = '0'; i.step = '0.5'; i.inputMode = 'decimal'; i.value = val || ''; i.placeholder = 'no limit'; i.id = 'budget-' + which; l.htmlFor = i.id;
    const s = document.createElement('button'); s.type = 'button'; s.className = 'btn'; s.textContent = 'Set'; s.onclick = () => post('/api/budget', { which, usd: Number(i.value || 0) }).then(ok => ok && repaintUsage());
    i.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); s.click(); } };   // R683
    b.append(l, i, s);
  }
  body.append(b);
  if (u.models.some(m => m.provider === 'openrouter')) {   // R681: only OpenRouter models have prices to refresh; R397: the same refresh as the model menu
    const rb = document.createElement('button'); rb.type = 'button'; rb.className = 'btn'; rb.id = 'usage-prices'; rb.textContent = 'Refresh OpenRouter prices';
    rb.style.marginTop = '16px'; rb.onclick = async () => { rb.disabled = true; rb.textContent = 'Refreshing…'; await refreshPrices(); repaintUsage(); };
    body.append(rb);
  }
  if (!$('view').open) $('view').showModal();
}
// R693: an answer that arrives after the window was closed (or reused) does not open it again
function repaintUsage() { if ($('view').open && $('view-title').textContent === 'Usage and cost') openUsage(); }
if (G('usage-btn')) G('usage-btn').onclick = openUsage;
if (G('cost')) { G('cost').onclick = openUsage; G('cost').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openUsage(); } }; }   // R626
const openCtx = () => (window.openContext || openUsage)();   // R651: the Commands window's Context section, where there is one
$('ctx').onclick = openCtx; $('ctx').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openCtx(); } };   // R392 bug 18 / U16
if (G('edit-cancel')) G('edit-cancel').onclick = () => endEdit();
// R392 voice input: record in the browser, the server turns it into text (SpeechToText's whisper), the text lands in the message box
if (G('mic')) (function () {
  const mic = G('mic'); let rec = null, chunks = [], asking = false;
  mic.onclick = async () => {
    if (rec) { rec.stop(); return; }
    if (asking) return;   // R669: a second tap while the browser asks no longer leaves a microphone on
    asking = true;
    let stream; try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch (e) { note('microphone not available: ' + e.message, true); return; } finally { asking = false; }
    chunks = [];
    try { rec = new MediaRecorder(stream); } catch (e) { stream.getTracks().forEach(t => t.stop()); note('recording is not supported here: ' + e.message, true); return; }
    rec.ondataavailable = e => e.data.size && chunks.push(e.data);
    rec.onstop = async () => {
      stream.getTracks().forEach(t => t.stop()); mic.classList.remove('rec'); mic.setAttribute('aria-pressed', 'false'); rec = null; { const t = $('text'); if (t.dataset.ph) t.placeholder = $('go').classList.contains('queue') ? 'Queue a message…' : t.dataset.ph; }
      const blob = new Blob(chunks, { type: chunks[0] ? chunks[0].type : 'audio/webm' }); if (!blob.size) return;
      if (blob.size > 25e6) { note('recording too large: record a shorter one', true); return; }   // R693
      const busy = add('msg note', 'transcribing …');
      try {
        const r = await fetch('/api/transcribe?lang=' + encodeURIComponent(voiceLang().split('-')[0]), { method: 'POST', headers: { 'Authorization': 'Bearer ' + getToken() }, body: blob });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) note(d.error || 'HTTP ' + r.status, true);
        else if (d.text) { const t = $('text'); t.value += (t.value && !/\s$/.test(t.value) ? ' ' : '') + d.text; t.dispatchEvent(new Event('input')); t.focus(); }
        else note('no speech was heard');
      } catch (e) { note('offline: the recording was not transcribed', true); } finally { busy.remove(); }
    };
    rec.start(); mic.classList.add('rec'); mic.setAttribute('aria-pressed', 'true');
    $('text').placeholder = 'Listening… tap the microphone to stop';   // R683
  };
})();
refreshModel(true).then(stream);

// ── R377: the Chat page (Design Language flavour 3). Everything below runs only there. ──
// R402: the sidebar Chats list folds like the Menu sections (remembered in the same store); a search unfolds it.
if ($('chats-cap')) {
  const cap = $('chats-cap');
  const setChats = open => { document.body.classList.toggle('chats-folded', !open); cap.setAttribute('aria-expanded', String(open)); };
  const saveChats = open => { folds.chats = open; try { localStorage.setItem('aurora_web_folds', JSON.stringify(folds)); } catch {} };
  setChats(folds.chats !== false);
  const flip = () => { const open = document.body.classList.contains('chats-folded'); setChats(open); saveChats(open); };
  cap.onclick = flip; cap.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); } };
  if ($('search')) $('search').addEventListener('input', () => { if ($('search').value.trim()) setChats(true); });
}
let chatSearch = '', chatSeq = 0, chatTimer = 0;
const DAY = 86400000;
function agoShort(ms) { const m = Math.max(0, Date.now() - ms) / 60000; return m < 60 ? Math.max(1, Math.round(m)) + 'm' : m < 1440 ? Math.round(m / 60) + 'h' : m < 10080 ? Math.round(m / 1440) + 'd' : Math.round(m / 10080) + 'w'; }
function bucket(ms) {
  const t0 = new Date(); t0.setHours(0, 0, 0, 0); const d = t0.getTime();
  if (ms >= d) return 'Today'; if (ms >= d - DAY) return 'Yesterday'; if (ms >= d - 7 * DAY) return 'Previous 7 days'; if (ms >= d - 30 * DAY) return 'Previous 30 days';
  return new Date(ms).toLocaleString(undefined, { month: 'long', year: new Date(ms).getFullYear() === t0.getFullYear() ? undefined : 'numeric' });
}
const FINE = () => matchMedia('(hover:hover) and (pointer:fine)').matches;   // R383: drag and drop only where there is a mouse
const ICO = { folder: 'M3 7h6l2 2h10v10H3z', del: 'M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12', edit: 'M4 20h4L19 9l-4-4L4 16z', chev: 'M9 6l6 6-6 6', more: 'M5 12h.01M12 12h.01M19 12h.01', x: 'M6 6l12 12M18 6L6 18', share: 'M4 13v6h16v-6M12 3v12M8 7l4-4 4 4', dl: 'M12 4v11M7 10l5 5 5-5M5 19h14' };
function icon(d) {
  const NS = 'http://www.w3.org/2000/svg', v = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
  for (const [k, x] of Object.entries({ viewBox: '0 0 24 24', width: 16, height: 16, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) v.setAttribute(k, x);
  p.setAttribute('d', d); v.append(p); return v;
}
function iconBtn(cls, label, d) { const b = document.createElement('button'); b.type = 'button'; b.className = 'mini ' + cls; b.title = label; b.setAttribute('aria-label', label); b.append(icon(d)); return b; }
let chatRows = [], chatFolders = [], chatDrag = null, chatDirty = false, movedChat = '';   // R637: chatDrag = the chat being dragged; the list is not redrawn under it
function chatRow(x, q, inFolder) {
  const ms = x.ts ? x.ts * 1000 : new Date(x.when.replace(' ', 'T')).getTime();   // R392: epoch from the server, no timezone guess
  const b = document.createElement('div'); b.setAttribute('role', 'button'); b.tabIndex = 0;
  b.className = 'chat' + (x.current ? ' cur' : '') + (inFolder ? ' in' : ''); b.dataset.chat = x.id;
  if (x.current) b.setAttribute('aria-current', 'true');
  if (!q && FINE()) b.draggable = true;
  const t = document.createElement('span'); t.className = 'ct'; t.textContent = x.first || 'New Chat';
  const a = document.createElement('span'); a.className = 'ca'; a.textContent = agoShort(ms);
  const n = document.createElement('span'); n.className = 'cn'; n.textContent = x.prompts || ''; n.title = (x.prompts || 0) + ' message' + (x.prompts === 1 ? '' : 's') + ' sent';
  b.title = (x.first || 'New Chat') + '\n' + x.when + ' · ' + x.short + ' · ' + (x.prompts || 0) + ' sent';
  if (q && x.hits) { n.textContent = x.hits; n.title = x.hits + ' matching message' + (x.hits === 1 ? '' : 's') + (x.capped ? ' (only the newest part of this long chat was searched)' : ''); }   // R418 (I1)
  const hit = q && x.snippet ? document.createElement('span') : null;
  if (hit) { hit.className = 'chit'; hit.textContent = plainSnippet(x.snippet); b.classList.add('hit'); }   // R677: the name, then the matching line
  b.append(t, n, a, ...(hit ? [hit] : []), iconBtn('cm', 'More', ICO.more), ...(q ? [] : [iconBtn('cf', 'Move to folder', ICO.folder)]), iconBtn('cs', 'Share link', ICO.share), iconBtn('cd', 'Download chat', ICO.dl), iconBtn('cr', 'Rename chat', ICO.edit), iconBtn('cx', 'Delete chat', ICO.del)); return b;
}
const plainSnippet = s => mdPlain(s).replace(/\*\*|__|~~|`+|\]\([^)]*\)?|!?\[/g, '').replace(/\s+/g, ' ').trim();   // a cut snippet leaves half a mark
// R679: where the keyboard was in the chat list, so a redraw or a closed window gives it back
function rowKey(el) {
  const r = el && el.closest && el.closest('#sessions [data-chat], #sessions [data-folder]'); if (!r) return null;
  const mini = el.closest('.mini');
  return { sel: r.dataset.chat ? '[data-chat="' + r.dataset.chat + '"]' : '[data-folder="' + r.dataset.folder + '"] > .fh', cls: mini ? [...mini.classList].find(c => c !== 'mini') : '' };
}
function focusRow(k) {
  const row = k && $('sessions').querySelector(k.sel); if (!row) return false;
  row.focus(); const b = k.cls && row.querySelector('.' + k.cls); if (b) b.focus();   // the row first: its buttons show while it has the focus
  return true;
}
let rowReturn = null;
if (window.AURORA_CHAT) {
  $('sessions').addEventListener('click', e => { if (e.target.closest('.mini:not(.cm)')) rowReturn = rowKey(e.target); }, true);
  for (const id of ['confirm', 'export']) if (document.getElementById(id)) document.getElementById(id).addEventListener('close', () => setTimeout(() => {
    const k = rowReturn; if (!k || document.querySelector('dialog:modal')) return; rowReturn = null;
    if (document.activeElement === document.body && !focusRow(k)) $('new-chat').focus();
  }, 0));
}
async function chatList() {
  const seq = ++chatSeq, q = chatSearch;
  if ($('sessions').querySelector('form.nm')) return;   // a name is being typed: don't redraw under it
  if (chatDrag) { chatDirty = true; return; }
  try {
    const r = await fetch(q ? '/api/search?q=' + encodeURIComponent(q) : '/api/sessions?limit=60', { headers: hdr() }); if (!r.ok) return chatListFailed(seq, q);
    const body = await r.json(); if (chatDrag) { chatDirty = true; return; }
    const list = body.sessions, dirs = q ? [] : (body.folders || []); if (seq !== chatSeq || $('sessions').querySelector('form.nm')) return; if (!q) chatFolders = dirs;
    chatRows = list;
    const box = $('sessions'), out = []; let last = '';
    const had = box.contains(document.activeElement) ? rowKey(document.activeElement) : null;
    const keep = () => { if (had && !focusRow(had)) $('new-chat').focus(); };
    const cur = list.find(x => x.current);
    const title = $('chat-title'); if (title && !q) { const ct = (cur && cur.first) || 'New Chat'; if (panelDlg) title.dataset.chat = ct; else title.textContent = ct; document.title = (cur && cur.first ? cur.first.slice(0, 40) + ' · ' : '') + 'Aurora'; }   // R675: search results are not the open chat's name
    const rows = list.filter(x => x.first || x.current);
    for (const f of dirs) {
      const mine = rows.filter(x => x.folder === f.id);
      const w = document.createElement('div'); w.className = 'fold' + (f.open ? ' open' : ''); w.dataset.folder = f.id;
      const h = document.createElement('div'); h.className = 'fh'; h.setAttribute('role', 'button'); h.tabIndex = 0; h.setAttribute('aria-expanded', String(f.open));
      const c = document.createElement('span'); c.className = 'chev'; c.append(icon(ICO.chev));
      const n = document.createElement('span'); n.className = 'fn'; n.textContent = f.name;
      const k = document.createElement('span'); k.className = 'ca'; k.textContent = mine.length || '';
      h.append(c, n, k, iconBtn('fr', 'Rename folder', ICO.edit), iconBtn('fx', 'Delete folder', ICO.del)); w.append(h);
      if (f.open) fillFolder(w, mine);
      out.push(w);
    }
    const loose = rows.filter(x => !x.folder);
    if (!loose.length && !dirs.length) { const e = document.createElement('p'); e.className = 'empty'; e.textContent = q ? 'No chat contains “' + q + '”.' : 'No chats yet.'; box.replaceChildren(e); return; }
    for (const x of loose) {
      const g = q ? 'Results' : bucket(x.ts ? x.ts * 1000 : new Date(x.when.replace(' ', 'T')).getTime());
      if (g !== last) { const h = document.createElement('h3'); h.className = 'grp'; h.textContent = g; out.push(h); last = g; }
      out.push(chatRow(x, q, false));
    }
    box.replaceChildren(...out); keep();
    if (movedChat) {   // R637: where it went
      const m = box.querySelector('[data-chat="' + movedChat + '"]') || box.querySelector('[data-folder="' + ((list.find(x => x.id === movedChat) || {}).folder || '-') + '"]');
      movedChat = ''; if (m) { m.classList.add('moved'); m.scrollIntoView({ block: 'nearest' }); setTimeout(() => m.classList.remove('moved'), 1600); }
    }
  } catch (e) { chatListFailed(seq, q); }
}
// R682: an empty sidebar says why and offers another try; rows already there stay. A failed search says so too.
function chatListFailed(seq, q) {
  const box = $('sessions'); if (seq !== chatSeq || chatDrag || (!q && box.querySelector('[data-chat], [data-folder]'))) return;
  if (box.querySelector('[data-failed="' + (q ? 'q' : 'all') + '"]')) return;   // said already: the button stays under the pointer
  const p = document.createElement('p'); p.className = 'empty'; p.textContent = q ? 'Search did not reach the server.' : 'Could not load the chats.';
  p.dataset.failed = q ? 'q' : 'all';
  const b = document.createElement('button'); b.type = 'button'; b.className = 'btn'; b.textContent = 'Try again'; b.onclick = () => chatList();
  box.replaceChildren(p, b);
}
function fillFolder(w, mine) {
  for (const x of mine) w.append(chatRow(x, '', true));
  if (!mine.length) { const e = document.createElement('p'); e.className = 'nochats'; e.textContent = FINE() ? 'Drag a chat here' : 'No chats here yet'; w.append(e); }
}
// R637: every way to move a chat ends here: shown at once, said, undoable
async function moveChat(id, folder, undoing) {
  const x = chatRows.find(r => r.id === id); if (!x || (x.folder || '') === folder) return;
  const was = x.folder || ''; movedChat = id;
  if (!await post('/api/chat/move', { chat: id, folder })) { movedChat = ''; return chatList(); }
  const f = chatFolders.find(y => y.id === folder);
  sideToast(undoing ? 'Moved back' : folder ? 'Moved to ' + (f ? f.name : 'the folder') : 'Taken out of the folder', undoing ? null : () => moveChat(id, was, true));
  await chatList();
}
async function moveToNewFolder(id) {
  let d = null;
  try { const r = await fetch('/api/folder/create', { method: 'POST', headers: hdr(), body: JSON.stringify({ name: 'New folder' }) }); d = await r.json().catch(() => ({})); if (!r.ok) { note(plainError(r, d), true); return; } }
  catch (e) { note('offline: the folder was not made', true); return; }
  chatFolders.unshift({ id: d.id, name: 'New folder', open: true }); await moveChat(id, d.id);
  const b = $('sessions').querySelector('[data-folder="' + d.id + '"] .fr'); if (b) b.click();   // its name is typed right away
}
let toastTimer = 0;
function sideToast(text, undo) {
  let t = document.getElementById('side-toast');
  if (!t) { t = document.createElement('div'); t.id = 'side-toast'; t.setAttribute('role', 'status'); $('sessions').after(t); }
  const s = document.createElement('span'); s.className = 'grow'; s.textContent = text; t.replaceChildren(s);
  if (undo) { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn'; b.textContent = 'Undo'; b.onclick = () => { t.hidden = true; undo(); }; t.append(b); }
  t.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 7000);
}
// R637: the same move without a mouse (touch, keyboard)
function moveMenu(id, anchor) {
  const x = chatRows.find(r => r.id === id); if (!x) return;
  const old = document.getElementById('move-menu'); if (old) old.remove();
  const m = document.createElement('div'); m.id = 'move-menu'; m.setAttribute('role', 'menu'); m.setAttribute('aria-label', 'Move to folder');
  const close = back => { m.remove(); document.removeEventListener('pointerdown', out, true); removeEventListener('resize', gone); side_.removeEventListener('scroll', gone); if (back && anchor.isConnected) { anchor.closest('[data-chat]').focus(); anchor.focus(); } };   // the row first: its buttons show while it has the focus
  const side_ = $('sessions'), out = e => { if (!m.contains(e.target)) close(false); }, gone = () => close(false);
  const item = (label, f, on) => {
    const b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', on == null ? 'menuitem' : 'menuitemradio'); if (on != null) b.setAttribute('aria-checked', String(on));
    b.append(icon(on == null ? (label === 'New folder…' ? 'M12 5v14M5 12h14' : ICO.x) : ICO.folder)); const s = document.createElement('span'); s.className = 'grow'; s.textContent = label; b.append(s);
    if (on) { const c = document.createElement('span'); c.textContent = '✓'; c.setAttribute('aria-hidden', 'true'); b.append(c); }
    b.onclick = () => { close(true); f(); }; m.append(b);
  };
  for (const f of chatFolders) item(f.name, () => moveChat(id, f.id), f.id === x.folder);
  if (x.folder) item('Take out of the folder', () => moveChat(id, ''));
  item('New folder…', () => moveToNewFolder(id));
  m.onkeydown = e => {
    const bs = [...m.children], k = bs.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); }
    else if (e.key === 'Tab') close(true);
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); bs[(k + (e.key === 'ArrowDown' ? 1 : bs.length - 1)) % bs.length].focus(); }
    else if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); bs[e.key === 'Home' ? 0 : bs.length - 1].focus(); }
  };
  document.body.append(m); place(m, anchor); m.firstChild.focus();
  document.addEventListener('pointerdown', out, true); addEventListener('resize', gone); side_.addEventListener('scroll', gone, { passive: true });
}
// R383: a name typed in place (new folder, rename); Enter keeps it, Esc or leaving cancels.
function nameInput(initial, done, label = 'Folder name', allowEmpty = false) {
  const f = document.createElement('form'), i = document.createElement('input');
  f.className = 'nm'; i.value = initial; i.maxLength = 60; i.setAttribute('aria-label', label); i.setAttribute('enterkeyhint', 'done'); i.autocomplete = 'off'; f.append(i); f.input = i;
  let fin = false;
  const end = async ok => { if (fin) return; fin = true; const v = i.value.trim(), kb = document.activeElement === i, k = rowKey(f); if (ok && (v || allowEmpty) && v !== initial) await done(v); f.remove(); await chatList();
    if (kb && document.activeElement === document.body && !focusRow(k && { ...k, cls: k.sel.startsWith('[data-chat') ? 'cr' : 'fr' }) && G('new-folder')) $('new-folder').focus(); };   // R679
  f.onsubmit = e => { e.preventDefault(); end(true); };   // a form: phone keyboards send Enter as a submit, not always a keydown
  i.onkeydown = e => { e.stopPropagation(); if (e.key === 'Escape') end(false); };
  i.onblur = () => end(true);   // tapping away keeps a typed name; an empty or unchanged one is dropped
  f.onclick = e => e.stopPropagation(); return f;
}
// R622: the dialog names the thing, quoted, so a title is never read as part of the question
function named(kind, title) { const t = String(title || '').replace(/\s+/g, ' ').trim(); return t ? 'Delete the ' + kind + ' “' + (t.length > 60 ? t.slice(0, 59) + '…' : t) + '”?' : 'Delete this ' + kind + '?'; }
async function deleteChat(id) {
  const x = chatRows.find(r => r.id === id);
  if (!await askConfirm(named('chat', x && x.first), 'It leaves this list. The terminal version keeps it.', 'Delete')) return;
  await deleteOpen(x && x.current ? id : '', '/api/chat/delete', { id });
}
// R682: the open chat cannot be deleted, so it is left first; when the delete then fails it is opened again
async function deleteOpen(open, path, body) {
  if (open && !await post('/api/command', { name: 'clear' })) return;
  if (!await post(path, body) && open) await post('/api/resume', { id: open });
  chatList();
}
async function deleteFolder(id) {
  const mine = chatRows.filter(r => r.folder === id);
  if (!await askConfirm(named('folder', (chatFolders.find(f => f.id === id) || {}).name), 'It and its ' + mine.length + ' chat' + (mine.length === 1 ? '' : 's') + ' leave this list. The terminal version keeps them.', 'Delete')) return;
  await deleteOpen((mine.find(r => r.current) || {}).id || '', '/api/folder/delete', { id });
}
function isPhone() { return matchMedia('(max-width:768px)').matches; }
if (window.AURORA_CHAT) {
  const side = $('sessions');
  side.addEventListener('click', async e => {
    if (e.target.closest('form.nm')) return;   // typing a name inside a row must not open the chat
    const cm = e.target.closest('.cm');
    if (cm) { e.stopPropagation(); const row = cm.closest('[data-chat]'); side.querySelectorAll('.chat.open').forEach(r => r !== row && r.classList.remove('open')); row.classList.toggle('open'); return; }   // R392 U11
    const cr = e.target.closest('.cr'), cx = e.target.closest('.cx'), fx = e.target.closest('.fx'), fr = e.target.closest('.fr'), fh = e.target.closest('.fh'), b = e.target.closest('[data-chat]');
    if (cr) {   // R385: rename in place; emptying the name brings the first message back
      e.stopPropagation(); const row = cr.closest('[data-chat]'), t = row.querySelector('.ct'), id = row.dataset.chat, x = chatRows.find(r => r.id === id);
      const inp = nameInput(x && x.renamed ? x.first : '', v => post('/api/chat/rename', { id, name: v }), 'Chat name', true);
      inp.input.placeholder = (x && x.first) || 'New Chat'; row.draggable = false; t.replaceWith(inp); inp.input.focus(); inp.input.select(); return;
    }
    if (cx) { e.stopPropagation(); return deleteChat(cx.closest('[data-chat]').dataset.chat); }
    const cf = e.target.closest('.cf'); if (cf) { e.stopPropagation(); return moveMenu(cf.closest('[data-chat]').dataset.chat, cf); }
    const cs = e.target.closest('.cs'); if (cs) { e.stopPropagation(); return shareChat(cs.closest('[data-chat]').dataset.chat); }
    const cd = e.target.closest('.cd'); if (cd) { e.stopPropagation(); return exportChat(cd.closest('[data-chat]').dataset.chat); }   // R421
    if (fx) { e.stopPropagation(); return deleteFolder(fx.closest('[data-folder]').dataset.folder); }
    if (fr) {
      e.stopPropagation(); const w = fr.closest('[data-folder]'), n = w.querySelector('.fn');
      const inp = nameInput(n.textContent, v => post('/api/folder/rename', { id: w.dataset.folder, name: v })); n.replaceWith(inp); inp.input.focus(); inp.input.select(); return;
    }
    if (fh) {   // R682: opens or closes at once, then the server is told
      e.stopPropagation(); if (e.target.closest('input')) return;
      const w = fh.parentNode, id = w.dataset.folder, open = !w.classList.contains('open');
      w.classList.toggle('open', open); fh.setAttribute('aria-expanded', String(open)); [...w.children].forEach(c => c !== fh && c.remove());
      if (open) fillFolder(w, chatRows.filter(r => r.folder === id && (r.first || r.current)));
      await post('/api/folder/open', { id, open }); return chatList();
    }
    if (!b) return;
    e.stopPropagation();
    if (isPhone()) sidebar(false);
    if (panelDlg && !(await closePanel())) return;   // R418: a chat tapped while Notes/Files fill the page goes back to the chat
    if (b.classList.contains('cur')) { if (chatSearch) markMatches(chatSearch); return; }
    if (await post('/api/resume', { id: b.dataset.chat })) { stick = true; pendingMark = chatSearch; }
  }, true);
  side.addEventListener('keydown', e => { const t = e.target; if ((e.key === 'Enter' || e.key === ' ') && (t.matches('[data-chat]') || t.matches('.fh'))) { e.preventDefault(); t.click(); } });
  // R383/R637: drag a chat onto a folder to file it; onto the plain list, or the bar at the bottom, to take it out or
  // give it a new folder (mouse only; the Move to folder button does the same on touch and keyboard).
  let over = null, spring = 0, edgeT = 0, edgeD = 0;
  const bar = document.createElement('div'); bar.id = 'dropbar';
  const targetOf = e => {   // {el, go} under the pointer, or null where a drop would change nothing
    const z = e.target.closest('#dropbar [data-drop]');
    if (z) return { el: z, go: z.dataset.drop === 'new' ? moveToNewFolder : id => moveChat(id, '') };
    if (e.target.closest('#dropbar')) return null;
    const w = e.target.closest('[data-folder]');
    if (w) return w.dataset.folder === chatDrag.folder ? null : { el: w, go: id => moveChat(id, w.dataset.folder) };
    return chatDrag.folder ? { el: side, go: id => moveChat(id, '') } : null;
  };
  const setOver = el => {
    if (el === over) return;
    if (over) over.classList.remove('over');
    clearTimeout(spring); over = el; if (!el) return; el.classList.add('over');
    if (el.dataset.folder && !el.classList.contains('open')) spring = setTimeout(() => {   // a closed folder opens under a held chat
      el.classList.add('open'); el.querySelector('.fh').setAttribute('aria-expanded', 'true'); fillFolder(el, chatRows.filter(r => r.folder === el.dataset.folder));
      post('/api/folder/open', { id: el.dataset.folder, open: true }); chatDirty = true;
    }, 650);
  };
  const edge = () => { edgeT = 0; if (!chatDrag || !edgeD) return; (side.scrollHeight > side.clientHeight ? side : $('side')).scrollTop += edgeD; edgeT = requestAnimationFrame(edge); };
  const endDrag = () => {
    if (!chatDrag) return;
    setOver(null); edgeD = 0; chatDrag.row.classList.remove('dragging'); chatDrag.ghost.remove(); chatDrag = null;
    bar.remove(); side.classList.remove('dnd');
    if (chatDirty) { chatDirty = false; chatList(); }
  };
  side.addEventListener('dragstart', e => {
    const row = e.target.closest('[data-chat]'), x = row && chatRows.find(r => r.id === row.dataset.chat); if (!x) return;
    const ghost = document.createElement('div'); ghost.id = 'drag-ghost'; ghost.textContent = row.querySelector('.ct').textContent; document.body.append(ghost);
    e.dataTransfer.setData('application/x-aurora-chat', x.id);   // not text/plain: dropped on the message box that typed the id
    e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setDragImage(ghost, -12, 12);
    chatDrag = { id: x.id, folder: x.folder || '', row, ghost };
    setTimeout(() => {   // Chrome ends a drag whose page changes inside dragstart
      if (!chatDrag) return;
      row.classList.add('dragging'); side.classList.add('dnd'); bar.replaceChildren();
      for (const [k, label, d] of [...(chatDrag.folder ? [['out', 'Take out', ICO.x]] : []), ['new', 'New folder', 'M12 5v14M5 12h14']]) {
        const z = document.createElement('div'); z.dataset.drop = k; z.append(icon(d), label); bar.append(z);
      }
      side.append(bar);
    }, 0);
  });
  side.addEventListener('dragend', endDrag);
  addEventListener('keydown', e => { if (e.key === 'Escape') endDrag(); });
  const onOver = e => {   // dragenter too: a quick drop may come before the first dragover
    if (!chatDrag) return;
    const t = targetOf(e); setOver(t && t.el);
    if (t) { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }
    const b = side.getBoundingClientRect(), low = b.bottom - (bar.offsetHeight || 0);
    edgeD = e.target.closest('#dropbar') ? 0 : e.clientY < b.top + 36 ? -8 : e.clientY > low - 28 ? 8 : 0;
    if (edgeD && !edgeT) edgeT = requestAnimationFrame(edge);
  };
  side.addEventListener('dragenter', onOver); side.addEventListener('dragover', onOver);
  side.addEventListener('dragleave', e => { if (chatDrag && !side.contains(e.relatedTarget)) { setOver(null); edgeD = 0; } });
  side.addEventListener('drop', e => {
    if (!chatDrag) return; e.preventDefault();
    const t = targetOf(e), id = chatDrag.id; endDrag(); if (t) t.go(id);
  });
  $('new-folder').onclick = () => {
    if (document.body.classList.contains('chats-folded') && $('chats-cap')) $('chats-cap').click();   // R411: it makes a chat folder, so show the chats
    if (side.querySelector('form.nm')) return;
    const row = document.createElement('div'); row.className = 'fh newf';
    const inp = nameInput('', async v => { await post('/api/folder/create', { name: v }); });
    inp.input.placeholder = 'Folder name'; row.append(inp); side.prepend(row); inp.input.focus();
  };
  $('new-chat').onclick = async () => {
    if (isPhone()) sidebar(false);
    if (panelDlg) { if (await closePanel()) $('text').focus(); return; }   // R418: it reads Back to chat while Notes/Files are open
    await post('/api/command', { name: 'clear' }); $('text').focus();
  };
  $('search').addEventListener('input', e => { clearTimeout(chatTimer); chatTimer = setTimeout(() => { chatSearch = e.target.value.trim().length >= 2 ? e.target.value.trim() : ''; chatList(); }, 250); });
  $('search').addEventListener('keydown', e => { if (e.key === 'Escape') { e.target.value = ''; chatSearch = ''; chatList(); } });
  if (G('settings-btn')) {   // R431: Settings (bottom of the sidebar) fill the right side like Notes and Files; the ••• menu is gone
    const dlg = $('settings');
    window.openSettings = async focus => {
      if (isPhone()) sidebar(false);
      if (panelDlg !== dlg && !(await openPanel(dlg, 'Settings'))) return;
      if (focus && G(focus)) G(focus).focus();
    };
    $('settings-btn').onclick = () => window.openSettings();
    $('set-close').onclick = () => dlg.close();
    dlg.addEventListener('close', () => panelGone(dlg));
  }
  $('jump').onclick = () => { stick = true; log.scrollTo({ top: log.scrollHeight, behavior: 'smooth' }); };
  $('scrim').onclick = () => sidebar(false);
  $('sb-close').onclick = () => sidebar(false);
  chatList();   // don't wait for the stream's first event: a slow phone link shows the list at once
}

// R392 U3: a popup opens above its button if it fits, else below, else pinned inside the visible area (keyboard up), scrolling inside.
function place(menu, anchor) {
  const vh = window.visualViewport ? visualViewport.height : innerHeight, t = anchor.getBoundingClientRect();
  menu.style.maxHeight = (vh - 8) + 'px';
  const h = Math.min(menu.scrollHeight, vh - 8), w = menu.offsetWidth;
  menu.style.left = Math.max(4, Math.min(t.right - w, innerWidth - w - 4)) + 'px';
  menu.style.top = (t.top - h - 6 >= 4 ? t.top - h - 6 : t.bottom + 6 + h <= vh ? t.bottom + 6 : Math.max(4, vh - h - 4)) + 'px';
}
// R387: the model name is a button that opens the list of configured models, like the TUI's /model.
(function () {
  const tag = $('model'); if (!tag) return;
  tag.setAttribute('role', 'button'); tag.tabIndex = 0; tag.style.cursor = 'pointer'; tag.title = 'Choose the model';
  const css = document.createElement('style');
  css.textContent = '#model-menu{position:fixed;z-index:50;min-width:200px;max-width:min(92vw,360px);max-height:60vh;overflow:auto;background:var(--panel,#fff);color:var(--fg,#000);border:1px solid var(--line,#ccc);border-radius:var(--r-md,8px);padding:4px;box-shadow:0 6px 24px rgba(0,0,0,.25)}'
    + '#model-menu button{display:flex;justify-content:space-between;gap:12px;width:100%;text-align:left;background:none;border:0;border-radius:var(--r-sm,6px);padding:8px 10px;color:inherit;font:inherit;cursor:pointer}'
    + '#model-menu button:hover:not(:disabled){background:var(--hover,#eee)}#model-menu button:disabled{opacity:.5;cursor:not-allowed}'
    + '#model-menu small{color:var(--dim,#666)}#model-menu .cur{font-weight:600}#model-menu .prices{border-top:1px solid var(--line,#ccc);border-radius:0;margin-top:4px}#model-menu .prices+.prices{border-top:0;margin-top:0}'
    + '#model-menu{min-width:280px;max-width:min(92vw,420px);padding:6px}'
    + '#model-menu .mm{display:grid;grid-template-columns:18px 1fr;column-gap:6px;row-gap:2px;align-items:baseline;padding:8px 10px}'
    + '#model-menu .mm .ck{grid-row:1/3;color:var(--accent,#7c9);font-weight:700}'
    + '#model-menu .mm .nm{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}'
    + '#model-menu .mm small{grid-column:2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:12px;min-width:0}'
    + '#model-menu .mm.cur{background:var(--hover,#eee)}'
    + '@media (pointer:coarse){#model-menu button{min-height:44px;align-items:center}}';
  document.head.appendChild(css);
  let menu = null, loading = false;
  const close = () => { if (menu) { menu.remove(); menu = null; } };
  async function open() {
    if (menu) return close();
    if (loading) return;   // R669: two quick clicks made two menus, one that never closed
    loading = true;
    const r = await fetch('/api/models', { headers: hdr() }).catch(() => null);
    const d = r && r.ok ? await r.json().catch(() => null) : null;
    loading = false;
    if (!d) { note('could not load the model list', true); return; }
    const list = d.models || [];
    menu = document.createElement('div'); menu.id = 'model-menu'; menu.setAttribute('role', 'menu');
    for (const m of list) {
      const b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', 'menuitem');
      b.className = 'mm' + (m.current ? ' cur' : ''); b.title = m.model === 'local' ? m.provider : m.model;
      // a name line that never wraps ("kimi-k3"), and a quieter line under it: maker · provider · price
      const slash = m.model.lastIndexOf('/'), local = m.model === 'local';
      const ck = document.createElement('span'); ck.className = 'ck'; ck.textContent = m.current ? '✓' : ''; ck.setAttribute('aria-hidden', 'true');
      const name = document.createElement('span'); name.className = 'nm'; name.textContent = local ? m.provider : m.model.slice(slash + 1);
      const prov = document.createElement('small');
      const bits = local ? ['local', m.ready ? 'whatever is loaded' : 'no key'] : [...(slash > 0 ? [m.model.slice(0, slash)] : []), m.provider, ...(m.ready ? [] : ['no key'])];
      prov.textContent = bits.join(' · ');
      if (m.price) { prov.textContent += ' · ' + priceText(m.price); prov.title = priceTitle(m.price); }   // R397
      b.append(ck, name, prov); b.disabled = !m.ready;
      b.onclick = async () => { close(); if (await post('/api/model', { i: m.i })) { refreshModel(); post('/api/wake', {}); } };   // R426: picking a sleeping model wakes it
      menu.appendChild(b);
    }
    if (list.some(m => m.provider === 'openrouter')) {   // R397: refresh the OpenRouter prices from the catalog now
      const at = Math.max(0, ...list.filter(m => m.price && m.price.at).map(m => m.price.at));
      const rb = document.createElement('button'); rb.type = 'button'; rb.id = 'prices-refresh'; rb.className = 'prices'; rb.setAttribute('role', 'menuitem');
      const l = document.createElement('span'); l.textContent = 'Refresh prices';
      const w = document.createElement('small'); w.textContent = at ? 'updated ' + ago(at) : 'never updated';
      rb.append(l, w);
      rb.onclick = async e => { e.stopPropagation(); rb.disabled = true; l.textContent = 'Refreshing…'; await refreshPrices(); close(); open(); };
      menu.appendChild(rb);
    }
    if (openModels) {   // R430: Edit models lives here, beside Refresh prices (it left the menu)
      const eb = document.createElement('button'); eb.type = 'button'; eb.id = 'models-edit'; eb.className = 'prices'; eb.setAttribute('role', 'menuitem');
      const l = document.createElement('span'); l.textContent = 'Edit models';
      const w = document.createElement('small'); w.textContent = 'config.yaml';
      eb.append(l, w); eb.onclick = e => { e.stopPropagation(); close(); openModels(); };
      menu.appendChild(eb);
    }
    document.body.appendChild(menu);
    place(menu, tag);
    const first = menu.querySelector('.mm.cur:not(:disabled)') || menu.querySelector('button:not(:disabled)'); if (first) first.focus();   // R675
    menu.onkeydown = e => {
      if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); close(); tag.focus(); return; }
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault(); const all = [...menu.querySelectorAll('button:not(:disabled)')], i = all.indexOf(document.activeElement), n = all.length;
      all[e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : (i + (e.key === 'ArrowDown' ? 1 : n - 1)) % n].focus();
    };
  }
  window.reopenModelMenu = () => { if (menu) { close(); open(); } };
  tag.onclick = open;
  tag.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } else if (e.key === 'Escape') close(); };
  document.addEventListener('click', e => { if (menu && !menu.contains(e.target) && e.target !== tag) close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
})();

// R389: Notes — plain-text notes kept on the server (shared by every device). Autosaves as you type; a phone shows the list, then the note.
if ($('notes-btn')) (function () {
  const dlg = $('notes'), shell = $('nshell'), list = $('note-list'), edit = $('note-edit'), empty = $('note-empty'),
        title = $('note-title'), text = $('note-text'), state = $('note-state'), meta = $('note-meta'), search = $('note-search'), summary = $('note-summary');
  let cur = null, curUpdated = null, timer = 0, saving = null, failed = false, searchT = 0, opening = 0;
  // R422: Personal / Work / Skills tabs; the tab shown is remembered on this device, a new note takes its type
  const NTYPES = { personal: 'Personal', work: 'Work', skills: 'Skills' }, NTYPE_KEY = 'aurora_web_note_type';
  let ntype = (() => { try { const t = localStorage.getItem(NTYPE_KEY); return NTYPES[t] ? t : 'personal'; } catch (e) { return 'personal'; } })();
  const paintTabs = () => document.querySelectorAll('#note-tabs .tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.type === ntype)));
  const setType = async t => { ntype = t; try { localStorage.setItem(NTYPE_KEY, t); } catch (e) {} paintTabs(); await load(); };
  paintTabs();
  // R433: changing tab closes the open note and opens the new tab's first note, or a new one when the tab has none;
  // a note left empty (no title, no text) when you change tab is deleted, so tab-hopping leaves no blank notes behind
  const AUTO_KEY = 'aurora_web_note_auto';   // R633: a reload still knows the blank note it made
  const setAuto = id => { autoMade = id; try { id ? sessionStorage.setItem(AUTO_KEY, id) : sessionStorage.removeItem(AUTO_KEY); } catch (e) {} };
  let autoMade = null; try { autoMade = sessionStorage.getItem(AUTO_KEY); } catch (e) {}   // the id of a note this page created because a tab was empty
  const isEmpty = () => !title.value.trim() && !summary.value.trim() && !text.value.trim();
  async function dropIfEmpty(all) {
    if (!cur || !isEmpty() || (!all && cur !== autoMade)) return;
    const id = cur; clearTimeout(timer); timer = 0; if (saving) await saving;
    try { await api('/api/notes/delete', { id, if_empty: true }); } catch (e) { return; }
    cur = null; if (autoMade === id) setAuto(null);
    return true;
  }
  // R437: opening Notes and each tab change run one after another, so a quick tab click never lands while the first
  // note is still loading (its text went into the new tab's editor) and two quick clicks never make two blank notes
  let chain = Promise.resolve();
  const serial = f => (chain = chain.then(f, f));
  const switchTab = t => serial(() => t === ntype ? null : doSwitch(t));
  async function doSwitch(t) {
    await dropIfEmpty(true);
    if (cur && !(await flush())) return;
    cur = null; search.value = ''; await setType(t);
    const first = list.querySelector('.n');
    if (first) { await open(first.dataset.id); return; }
    try { const d = await api('/api/notes/create', { title: '', text: '', type: t }); setAuto(d.id); await load(); await open(d.id); }
    catch (e) { say(e.message, true); }
  }
  document.querySelectorAll('#note-tabs .tab').forEach(t => t.onclick = () => switchTab(t.dataset.type));
  if (G('note-type')) G('note-type').onchange = async e => {   // R422: move the open note; the list follows it to its new tab
    const to = e.target.value; if (!cur) return;
    if (!(await flush())) { e.target.value = ntype; return; }   // the typed text is saved before the move
    try { await api('/api/notes/type', { id: cur, type: to }); flash('Moved to ' + NTYPES[to]); await setType(to); list.querySelectorAll('.n').forEach(b => b.toggleAttribute('aria-current', b.dataset.id === cur)); }
    catch (err) { say(err.message, true); e.target.value = ntype; }
  };
  const phone = () => matchMedia('(max-width:768px)').matches;
  const api = async (path, body, keep) => {
    const json = body === undefined ? '' : JSON.stringify(body);
    // R392 (bug 5): browsers refuse keepalive bodies over 64 KiB, so only a small save on page exit uses it
    const r = await fetch(path, body === undefined ? { headers: hdr() } : { method: 'POST', headers: hdr(), body: json, keepalive: !!keep && json.length < 60000 });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.error || 'HTTP ' + r.status); e.status = r.status; throw e; }
    return d;
  };
  const when = t => {
    const d = new Date(t * 1000), now = new Date(), days = (new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000;
    if (days === 0) return d.toLocaleTimeString('en', { hour: '2-digit', minute: '2-digit' });   // R392 U14: English, like the page
    if (days === 1) return 'Yesterday';
    if (days < 7) return d.toLocaleDateString('en', { weekday: 'short' });
    return d.toLocaleDateString('en', { day: 'numeric', month: 'short', year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' });
  };
  const counts = () => { const w = text.value.trim() ? text.value.trim().split(/\s+/).length : 0; meta.textContent = w + (w === 1 ? ' word' : ' words') + ' · ' + text.value.length + ' characters'; };
  const say = (t, err) => { state.textContent = t; state.style.color = err ? 'var(--bad)' : ''; if (err && window.AURORA_CHAT && !state.getClientRects().length) errToast(t); };   // R678
  // R468: a one-off confirmation (copied, moved) is a toast under the toolbar for 2.5 s, not the footer's save status
  let flashT = 0;
  const flash = t => { const el = $('note-toast'); if (!el) return say(t); const h = edit.querySelector('.nhead'); el.style.top = (h ? h.offsetTop + h.offsetHeight + 4 : 56) + 'px'; el.textContent = t; el.hidden = false; clearTimeout(flashT); flashT = setTimeout(() => { el.hidden = true; }, 2500); };

  const ktok = n => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k' : String(n || 0);
  async function load() {
    const q = search.value.trim();   // R422: a search looks in every type, and each hit says which
    const mine = ++listed;
    let d; try { d = await api('/api/notes?q=' + encodeURIComponent(q) + (q ? '' : '&type=' + ntype)); } catch (e) { say(e.message, true); return; }
    if (mine !== listed) return;   // R684: a slower, older answer never replaces a newer list
    if (dragging) { stale = true; return; }   // rows are not replaced under a drag
    const focused = list.contains(document.activeElement) && document.activeElement.dataset.id;
    list.replaceChildren();
    if (!q) {   // the open tab says what loading all its notes costs, roughly
      const tab = document.querySelector('#note-tabs .tab[data-type="' + ntype + '"]');
      if (tab) { const sum = d.notes.reduce((t, n) => t + (n.tokens || 0), 0); const c = document.createElement('small'); c.className = 'tok'; c.textContent = ktok(sum); tab.replaceChildren(NTYPES[ntype], c); tab.title = 'About ' + sum.toLocaleString('en') + ' tokens if every ' + NTYPES[ntype] + ' note is loaded into a chat'; }
    }
    if (!d.notes.length) {
      const p = document.createElement('p'); p.className = 'none';
      p.textContent = search.value.trim() ? 'No note matches.' : 'No ' + NTYPES[ntype] + ' notes yet. Use “New note” to write one.'; list.appendChild(p);
    }
    for (const n of d.notes) {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'n'; b.dataset.id = n.id;
      if (n.id === cur) b.setAttribute('aria-current', 'true');
      const t = document.createElement('b'); t.textContent = n.title || 'Untitled'; if (!n.title) t.className = 'un';
      const s = document.createElement('small'), a = document.createElement('span'), c = document.createElement('span');
      b.title = n.summary || ''; a.textContent = when(n.updated) + (q && NTYPES[n.type] ? ' · ' + NTYPES[n.type] : ''); c.textContent = n.summary || mdPlain(n.preview); s.append(a, c); b.append(t, s);
      const g = document.createElement('span'); g.className = 'grip'; g.title = 'Drag to reorder (or Alt+↑/↓)'; g.setAttribute('aria-hidden', 'true');
      g.textContent = '⠿'; g.onpointerdown = e => dragStart(e, b); b.append(g);
      b.onclick = () => { if (!dragged) open(n.id); };
      b.onkeydown = e => { if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); nudge(b, e.key === 'ArrowUp' ? -1 : 1); } };
      list.appendChild(b);
      if (n.id === focused) b.focus({ preventScroll: true });
    }
  }
  // R684: an autosave updates the saved note's own row; the whole list is fetched again only when rows may have changed
  function saved() {
    const row = list.querySelector('.n[data-id="' + cur + '"]');
    if (!row || search.value.trim()) return load();
    const t = row.querySelector('b'), [a, c] = row.querySelectorAll('small span');
    t.textContent = title.value.trim() || 'Untitled'; t.className = title.value.trim() ? '' : 'un';
    a.textContent = when(Date.now() / 1000); c.textContent = summary.value.trim() || mdPlain(text.value.slice(0, 200)); row.title = summary.value.trim();
    clearTimeout(listT); listT = setTimeout(load, 5000);   // and the tab's total, once typing has stopped
  }
  // R404: drag a note by its grip (mouse or touch) or Alt+↑/↓ to reorder; the order is kept on the server for every device.
  let dragged = false, dragging = false, stale = false, listed = 0, listT = 0;
  const rows = () => [...list.querySelectorAll('.n')];
  async function saveOrder(before) {
    const ids = rows().map(r => r.dataset.id);
    if (ids.join() === before.join()) return;
    try { await api('/api/notes/order', { ids }); } catch (e) { say('Order not saved: ' + e.message, true); await load(); }
  }
  function nudge(row, dir) {
    const before = rows().map(r => r.dataset.id), sib = dir < 0 ? row.previousElementSibling : row.nextElementSibling;
    if (!sib || !sib.classList.contains('n')) return;
    if (dir < 0) sib.before(row); else sib.after(row);
    row.focus(); saveOrder(before);
  }
  function dragStart(e, row) {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault(); e.stopPropagation();
    const before = rows().map(r => r.dataset.id), pid = e.pointerId;
    let moved = false, scrollT = 0, lastY = e.clientY;
    dragging = true; row.classList.add('dragging');   // listened on the document: moving the row in the DOM would drop a pointer capture
    const place = y => {
      for (const r of rows()) {
        if (r === row) continue;
        const b = r.getBoundingClientRect(), mid = b.top + b.height / 2;
        if (y < mid && r.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING) { r.before(row); moved = true; return; }
        if (y > mid && r.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_PRECEDING) { r.after(row); moved = true; }
      }
    };
    const edge = () => {   // near the top or bottom of the list: scroll it, keep placing
      const b = list.getBoundingClientRect(), d = lastY < b.top + 40 ? -8 : lastY > b.bottom - 40 ? 8 : 0;
      if (d) { list.scrollTop += d; place(lastY); }
      scrollT = requestAnimationFrame(edge);
    };
    scrollT = requestAnimationFrame(edge);
    const move = ev => { if (ev.pointerId !== pid) return; ev.preventDefault(); lastY = ev.clientY; place(lastY); };
    const end = ev => {
      if (ev.pointerId !== pid) return;
      cancelAnimationFrame(scrollT); row.classList.remove('dragging'); dragging = false;
      document.removeEventListener('pointermove', move); document.removeEventListener('pointerup', end); document.removeEventListener('pointercancel', end);
      if (moved) { dragged = true; setTimeout(() => { dragged = false; }, 0); saveOrder(before).then(() => { if (stale) { stale = false; load(); } }); }
      else if (stale) { stale = false; load(); }
    };
    document.addEventListener('pointermove', move, { passive: false }); document.addEventListener('pointerup', end); document.addEventListener('pointercancel', end);
  }
  const show = on => { edit.hidden = !on; empty.hidden = on; shell.classList.toggle('editing', on && phone()); };
  // R403: notes are Markdown. Edit shows the source, View the formatted note; a note with text opens in View, an empty one in Edit.
  const view = $('note-view'), modeBtn = $('note-mode');
  let viewing = false, splitOn = false, prevT = 0;   // R631: side by side on a wide screen, remembered on this device
  const SPLIT_KEY = 'aurora_web_note_split', wide = matchMedia('(min-width:1100px)'), splitBtn = $('note-split');
  try { splitOn = localStorage.getItem(SPLIT_KEY) === '1'; } catch (e) {}
  const split = () => splitOn && wide.matches && !viewing;
  const sumSize = () => { title.style.height = 'auto'; title.style.height = title.scrollHeight + 'px'; summary.style.height = 'auto'; summary.style.height = summary.scrollHeight + 'px'; $('note-sum-n').textContent = summary.value.length + '/160'; };
  function setMode(v) {
    const from = viewing ? view : text, at = from.scrollHeight > from.clientHeight ? from.scrollTop / (from.scrollHeight - from.clientHeight) : 0, flip = viewing !== !!v && !from.hidden;
    viewing = !!v; text.hidden = viewing; view.hidden = !viewing && !split();
    $('note-tools').hidden = viewing; $('note-body').classList.toggle('split', split()); splitBtn.setAttribute('aria-pressed', String(split()));
    modeBtn.textContent = viewing ? 'Edit' : 'View'; modeBtn.setAttribute('aria-pressed', String(viewing));
    modeBtn.title = viewing ? 'Edit the Markdown source (Ctrl+E)' : 'Show the formatted note (Ctrl+E)';
    if (!view.hidden) paintView();
    sumSize();   // only a shown box has a height to measure
    if (flip) { const to = viewing ? view : text; to.scrollTop = at * (to.scrollHeight - to.clientHeight); }   // the same place in both
  }
  function preview() { clearTimeout(prevT); if (split()) prevT = setTimeout(() => { if (split()) paintView(); }, 150); }
  splitBtn.onclick = () => { splitOn = !split(); try { localStorage.setItem(SPLIT_KEY, splitOn ? '1' : '0'); } catch (e) {} setMode(false); text.focus(); };
  wide.addEventListener('change', () => { if (!edit.hidden) setMode(viewing); });
  text.addEventListener('scroll', () => { if (split() && text.scrollHeight > text.clientHeight) view.scrollTop = text.scrollTop / (text.scrollHeight - text.clientHeight) * (view.scrollHeight - view.clientHeight); }, { passive: true });
  // R631: every change goes through the browser's own editing, so Ctrl+Z undoes it
  function put(a, b, str, s0, s1) {
    text.focus(); text.setSelectionRange(a, b);
    let ok = false; try { ok = a === b && !str ? true : document.execCommand(str ? 'insertText' : 'delete', false, str); } catch (e) {}
    if (!ok) { text.setRangeText(str, a, b, 'end'); text.dispatchEvent(new Event('input')); }
    if (s0 != null) text.setSelectionRange(s0, s1 == null ? s0 : s1);
  }
  function wrap(mark, close) {
    close = close || mark; const v = text.value, a = text.selectionStart, b = text.selectionEnd, n = mark.length, m = close.length;
    const solo = k => k.length !== 1 || !/[*~`]/.test(k) || (v[a - 2] !== k && v[b + 1] !== k);   // one * inside ** is not italics
    if (v.slice(a - n, a) === mark && v.slice(b, b + m) === close && solo(mark)) return put(a - n, b + m, v.slice(a, b), a - n, b - n);
    put(a, b, mark + v.slice(a, b) + close, a + n, b + n);
  }
  function eachLine(fn) {
    const v = text.value, a = text.selectionStart, b = text.selectionEnd, ls = v.lastIndexOf('\n', a - 1) + 1, e0 = b > a && v[b - 1] === '\n' ? b - 1 : b;
    const le = v.indexOf('\n', e0) < 0 ? v.length : v.indexOf('\n', e0), old = v.slice(ls, le).split('\n'), out = fn(old).join('\n');
    if (out === v.slice(ls, le)) return;
    if (a === b) { const c = Math.max(ls, a + out.length - (le - ls)); put(ls, le, out, c); } else put(ls, le, out, ls, ls + out.length);
  }
  const BULLET = /^(\s*)(?:[-*+]\s+\[[ xX]\]\s+|[-*+]\s+|\d{1,9}[.)]\s+)/;
  const listAs = (is, make) => eachLine(ls => { const on = ls.filter(l => l.trim()); const all = on.length && on.every(l => is.test(l)); let k = 0; return ls.map(l => !l.trim() && ls.length > 1 ? l : all ? l.replace(BULLET, '$1') : (/^\s*/.exec(l)[0] + make(++k) + l.replace(BULLET, '').replace(/^\s+/, ''))); });
  const linkIt = () => { const a = text.selectionStart, b = text.selectionEnd, t = text.value.slice(a, b) || 'text'; put(a, b, '[' + t + '](https://)', a + t.length + 3, a + t.length + 11); };
  const block = (pre, inner, post) => { const v = text.value, a = text.selectionStart, b = text.selectionEnd, t = v.slice(a, b) || inner, lead = a && v[a - 1] !== '\n' ? '\n' : ''; put(a, b, lead + pre + t + post, a + lead.length + pre.length, a + lead.length + pre.length + t.length); };
  const CMD = {
    bold: () => wrap('**'), italic: () => wrap('*'), strike: () => wrap('~~'), code: () => wrap('`'), link: linkIt,
    head: () => eachLine(ls => ls.map(l => { const m = /^(#{1,6})\s+/.exec(l), n = m ? m[1].length : 0, t = m ? l.slice(m[0].length) : l; return n >= 3 ? t : '#'.repeat(n + 1) + ' ' + t; })),
    ul: () => listAs(/^\s*[-*+]\s+(?!\[[ xX]\])/, () => '- '), ol: () => listAs(/^\s*\d{1,9}[.)]\s+/, k => k + '. '), task: () => listAs(/^\s*[-*+]\s+\[[ xX]\]\s+/, () => '- [ ] '),
    quote: () => eachLine(ls => ls.every(l => /^> ?/.test(l)) ? ls.map(l => l.replace(/^> ?/, '')) : ls.map(l => '> ' + l)),
    fence: () => block('```\n', 'code', '\n```\n'), table: () => block('| ', 'Column', ' | Column |\n| --- | --- |\n|  |  |\n'),
    undo: () => { text.focus(); document.execCommand('undo'); }, redo: () => { text.focus(); document.execCommand('redo'); },
  };
  const mod = /Mac|iP(hone|ad)/.test(navigator.platform) ? '⌘' : 'Ctrl+';
  for (const [k, name, face, key] of [['undo', 'Undo', 'M9 7L4 12l5 5M4 12h10a5 5 0 0 1 0 10', 'Z'], ['redo', 'Redo', 'M15 7l5 5-5 5M20 12H10a5 5 0 0 0 0 10'], null, ['head', 'Heading (tap again for a smaller one)', 'H'], ['bold', 'Bold', 'B', 'B'], ['italic', 'Italic', 'I', 'I'], ['strike', 'Strikethrough', 'S'], null,
    ['ul', 'Bullet list', 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01'], ['ol', 'Numbered list', '1.'], ['task', 'Checklist', 'M4 5h14v14H4zM8 12l3 3 5-6'], ['quote', 'Quote', 'M5 5v14M10 8h10M10 12h10M10 16h6'], null,
    ['link', 'Link', 'M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1', 'K'], ['code', 'Code', 'M9 7l-5 5 5 5M15 7l5 5-5 5'], ['fence', 'Code block', '{ }'], ['table', 'Table', 'M4 5h16v14H4zM4 10h16M4 15h16M12 5v14']].map(x => x || [])) {
    if (!k) { const s = document.createElement('span'); s.className = 'sep'; $('note-tools').append(s); continue; }
    const b = document.createElement('button'); b.type = 'button'; b.className = 'ib'; b.dataset.md = k; b.title = name + (key ? ' (' + mod + key + ')' : ''); b.setAttribute('aria-label', name);
    if (face.length < 4) { b.textContent = face; b.style.fontWeight = k === 'bold' || k === 'head' ? '700' : ''; b.style.fontStyle = k === 'italic' ? 'italic' : ''; b.style.textDecoration = k === 'strike' ? 'line-through' : ''; } else { const g = icon(face); g.setAttribute('width', 20); g.setAttribute('height', 20); b.append(g); }
    b.onpointerdown = b.onmousedown = e => e.preventDefault();   // the text keeps the focus, the selection and the phone's keyboard
    b.onclick = () => { CMD[k](); preview(); };
    $('note-tools').append(b);
  }
  text.addEventListener('paste', e => {   // a web address pasted over selected words makes a link
    const url = ((e.clipboardData && e.clipboardData.getData('text/plain')) || '').trim(), a = text.selectionStart, b = text.selectionEnd, t = text.value.slice(a, b);
    if (a === b || /[\n\[\]]/.test(t) || /^https?:\/\//.test(t) || !/^https?:\/\/[^\s()]+$/.test(url)) return;
    e.preventDefault(); put(a, b, '[' + t + '](' + url + ')');
  });
  function paintView() {
    const top = view.scrollTop;
    mdRender(view, text.value, { task: (line, on) => {   // a tick in View edits that line of the source, then autosaves
      const ls = text.value.split('\n');
      ls[line] = ls[line].replace(/^(\s*(?:[-*+]|\d+[.)])\s+)\[( |x|X)\]/, (m, p) => p + (on ? '[x]' : '[ ]'));
      text.value = ls.join('\n'); touch(); paintView();
    } });
    view.scrollTop = top;
  }
  modeBtn.onclick = () => { setMode(!viewing); (viewing ? view : text).focus(); };
  dlg.addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && (e.key === 'e' || e.key === 'E') && !edit.hidden) { e.preventDefault(); modeBtn.click(); } });

  // autosave: a short pause after typing; one request at a time, and one more if typing went on meanwhile
  const dirty = () => timer !== 0 || saving !== null;
  let countRaf = 0;   // R684: a long note is counted once per frame, however fast the typing
  function touch() { if (!countRaf) countRaf = requestAnimationFrame(() => { countRaf = 0; counts(); }); say('Editing…'); failed = false; clearTimeout(timer); timer = setTimeout(flush, 700); }
  async function flush(keep) {
    clearTimeout(timer); timer = 0;
    if (!cur) return true;
    if (saving) { await saving; return flush(keep); }   // R666: true only once what is typed now is saved
    const id = cur;
    saving = (async () => {
      try { const d = await api('/api/notes/save', { id, title: title.value, summary: summary.value, text: text.value, base: curUpdated }, keep); curUpdated = d.updated; failed = false; say('Saved'); }
      catch (e) {
        if (e.status === 404 && id === cur) {   // R392 (bug 14): deleted on another device: keep the text as a new note
          try { const d = await api('/api/notes/create', { title: title.value, summary: summary.value, text: text.value, type: (G('note-type') || {}).value || ntype }); cur = d.id; curUpdated = null; failed = false; say('This note was deleted on another device: your text was saved as a new note'); return; } catch (e2) { e = e2; }
        }
        if (e.status === 409 && keep) {   // R415 (bug 2): leaving the page, no one to ask: keep the text as a new note
          try { await api('/api/notes/create', { title: (title.value || 'Untitled') + ' (conflict copy)', summary: summary.value, text: text.value, type: (G('note-type') || {}).value || ntype }, true); failed = false; return; } catch (e5) { e = e5; }
        }
        if (e.status === 409 && id === cur && !keep) {   // R392 (bug 13): changed on another device since it was opened here
          const over = await askConfirm('Changed on another device', 'This note was edited elsewhere since you opened it. Overwrite it with your version, or cancel to load theirs (your last change here is lost).', 'Overwrite');
          if (over) { try { const d = await api('/api/notes/save', { id, title: title.value, summary: summary.value, text: text.value }); curUpdated = d.updated; failed = false; say('Saved (overwrote the other version)'); return; } catch (e3) { e = e3; } }
          else { try { const n = await api('/api/notes/' + id); title.value = n.title; summary.value = n.summary || ''; text.value = n.text; sumSize(); curUpdated = n.updated; counts(); if (viewing) paintView(); failed = false; say('Loaded the other version'); return; } catch (e4) { e = e4; } }
        }
        failed = true; say('Not saved: ' + e.message + ' — keep typing to retry', true);
      }
    })();
    await saving; saving = null;
    if (!failed) await saved();
    return !failed;
  }
  async function open(id) {
    const turn = ++opening;   // R666: only the note asked for last is shown, however the answers arrive
    if (id === cur) { if (phone()) show(true); return; }
    const dropped = await dropIfEmpty(false);   // R633
    if (!dropped && !(await flush())) return;
    try {
      const n = await api('/api/notes/' + id);
      if (turn !== opening || (dirty() && !(await flush())) || turn !== opening) return;   // R666: typed meanwhile: saved first
      cur = id; curUpdated = n.updated; title.value = n.title; summary.value = n.summary || ''; text.value = n.text; sumSize(); say(''); counts(); show(true); setMode(!!n.text.trim());
      noteInAddress(id);   // `/?notes=<id>` reopens Notes on this note
      if (G('note-type')) G('note-type').value = n.type || 'personal';   // R422
      const src = G('note-src');   // R418 (I3): a note saved from a reply opens that chat again
      if (src) { src.hidden = !n.source_session; src.onclick = async () => { if (await closePanel() && await post('/api/resume', { id: n.source_session })) stick = true; }; }
      list.querySelectorAll('.n').forEach(b => b.toggleAttribute('aria-current', b.dataset.id === id));
      if (dropped) { await load(); list.querySelectorAll('.n').forEach(b => b.toggleAttribute('aria-current', b.dataset.id === id)); }
      if (!phone() && !n.text && !n.title) title.focus();
    } catch (e) { say(e.message, true); }
  }
  if (G('note-link')) G('note-link').onclick = async () => {   // R460: a link that opens Aurora with this note loaded
    if (!cur) return;
    const url = location.origin + '/?note=' + cur;
    // R468: a short confirmation (the button's tooltip says what the link does); without clipboard access the
    // link is copied the old way, and only if that fails too is it offered in a box to copy by hand
    let ok = false;
    try { await navigator.clipboard.writeText(url); ok = true; }
    catch (e) { const ta = document.createElement('textarea'); ta.value = url; ta.style.cssText = 'position:fixed;opacity:0'; dlg.append(ta); ta.select(); try { ok = document.execCommand('copy'); } catch (e2) {} ta.remove(); }
    if (ok) flash('Link copied');
    else window.prompt('Copy this link:', url);
  };
  async function leave() { await dropIfEmpty(false); if (await flush()) { cur = null; noteInAddress(''); show(false); await load(); } }   // R433: Back drops a blank note the tab made

  const closeNotes = async () => { await dropIfEmpty(false); if (await flush(true) || await askConfirm('Close without saving?', 'The last change could not be saved.', 'Close')) dlg.close(); };
  // `/?notes=<id>`: the address bar names the open note, so a reload or a shared link opens Notes on it
  function noteInAddress(id) {
    const q = new URLSearchParams(location.search);
    if (id) q.set('notes', id); else q.delete('notes');
    const url = location.pathname + (q.toString() ? '?' + q : '') + location.hash;
    if (url !== location.pathname + location.search + location.hash) history.replaceState(history.state, '', url);
  }
  const openFrom = async id => {
    let n; try { n = await api('/api/notes/' + id); } catch (e) { noteInAddress(''); return; }
    if (n.type && NTYPES[n.type] && n.type !== ntype) { ntype = n.type; try { localStorage.setItem(NTYPE_KEY, ntype); } catch (e) {} paintTabs(); }
    await $('notes-btn').onclick();
    await serial(() => open(id));
  };
  window.openNote = openFrom;   // R629
  const linkNotes = (new URLSearchParams(location.search).get('notes') || '').trim();
  if (/^[0-9a-f]{12}$/.test(linkNotes)) setTimeout(() => openFrom(linkNotes), 0);
  $('notes-btn').onclick = async () => {   // R392 U17
    if (isPhone()) sidebar(false);
    if (panelDlg === dlg) return;
    if (!(await openPanel(dlg, 'Notes', async () => { await closeNotes(); return !dlg.open; }))) return;
    await serial(async () => {
      search.value = ''; cur = null; show(false); await load();
      const first = list.querySelector('.n'); if (first && !phone()) await open(first.dataset.id);   // R437: a desktop opens on the first note, as a tab change does
    });
  };
  $('note-new').onclick = async () => {
    if (!(await dropIfEmpty(false)) && !(await flush())) return;   // R633: a note made here and left empty is deleted
    try { const d = await api('/api/notes/create', { title: '', text: '', type: ntype }); setAuto(d.id); search.value = ''; cur = null; await load(); await open(d.id); title.focus(); }
    catch (e) { say(e.message, true); }
  };
  $('note-back').onclick = leave;
  $('note-close').onclick = closeNotes;
  dlg.addEventListener('click', e => { if (e.target === dlg && !dlg.classList.contains('panel')) closeNotes(); });   // R411: a tap outside the frame closes it
  dlg.addEventListener('cancel', e => { if (dirty() || (cur && cur === autoMade && isEmpty())) { e.preventDefault(); closeNotes(); } });
  dlg.addEventListener('close', () => { cur = null; noteInAddress(''); panelGone(dlg); });
  addEventListener('pagehide', () => { if (cur && dirty()) flush(true); });
  title.oninput = () => { if (/\n/.test(title.value)) title.value = title.value.replace(/\s*\n\s*/g, ' '); sumSize(); touch(); }; addEventListener('resize', () => { if (dlg.open && !edit.hidden) sumSize(); }); text.oninput = () => { touch(); preview(); };
  summary.oninput = () => { if (/\n/.test(summary.value)) summary.value = summary.value.replace(/\s*\n\s*/g, ' '); sumSize(); touch(); };
  summary.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); text.hidden ? view.focus() : text.focus(); } };
  title.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); summary.focus(); } };
  text.onkeydown = e => {
    if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); flush(); return; }
    const cmd = (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && { b: 'bold', i: 'italic', k: 'link' }[e.key.toLowerCase()];
    if (cmd && !e.isComposing) { e.preventDefault(); e.stopPropagation(); CMD[cmd](); return; }
    if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    // R440: Enter continues a list ("- ", "1. " counted on, "- [ ] " unticked); Enter on an empty item ends the list;
    // Tab / Shift+Tab indent or outdent a list line by two spaces (elsewhere Tab still moves the focus)
    const v = text.value, a0 = text.selectionStart, a1 = text.selectionEnd, ls = v.lastIndexOf('\n', a0 - 1) + 1;
    const le = v.indexOf('\n', a0) < 0 ? v.length : v.indexOf('\n', a0), line = v.slice(ls, le);
    const m = /^(\s*)([-*+]|(\d{1,9})([.)]))(\s+)(\[[ xX]\]\s+)?/.exec(line);
    if (e.key === 'Tab' && a0 !== a1 && v.slice(a0, a1).includes('\n')) {   // R631: several lines move together
      e.preventDefault(); eachLine(ls2 => ls2.map(l => e.shiftKey ? l.replace(/^ {1,2}/, '') : l ? '  ' + l : l)); return;
    }
    if (a0 !== a1 && ['`', '*', '_', '~'].includes(e.key)) { e.preventDefault(); wrap(e.key); return; }
    const qm = !m && e.key === 'Enter' && !e.shiftKey && a0 === a1 && /^((?:> ?)+)(.*)$/.exec(line);
    if (qm && a0 >= ls + qm[1].length) { e.preventDefault(); if (qm[2].trim()) put(a0, a0, '\n' + qm[1]); else put(ls, le, ''); return; }
    if (!m) return;
    if (e.key === 'Enter' && !e.shiftKey && a0 === a1 && a0 >= ls + m[0].length) {
      e.preventDefault();
      if (!line.slice(m[0].length).trim() && a0 === le) { put(ls, le, ''); }   // an empty item: end the list
      else {
        const mark = m[3] ? (parseInt(m[3], 10) + 1) + m[4] : m[2];
        put(a0, a1, '\n' + m[1] + mark + m[5] + (m[6] ? '[ ] ' : ''));
      }
      touch(); return;
    }
    if (e.key === 'Tab' && a0 === a1) {
      e.preventDefault();
      if (e.shiftKey) { const cut = Math.min(2, m[1].length); if (cut) put(ls, ls + cut, '', a0 - cut); }
      else put(ls, ls, '  ', a0 + 2);
      touch();
    }
  };
  search.oninput = () => { clearTimeout(searchT); searchT = setTimeout(load, 200); };
  $('note-copy').onclick = async () => {   // R684: in View mode the text box is hidden, so the old way copies from its own box
    let ok = false;
    try { await navigator.clipboard.writeText(text.value); ok = true; }
    catch (e) { const ta = document.createElement('textarea'); ta.value = text.value; ta.style.cssText = 'position:fixed;opacity:0'; dlg.append(ta); ta.select(); try { ok = document.execCommand('copy'); } catch (e2) {} ta.remove(); }
    if (ok) flash('Copied'); else flash('Could not copy');
  };
  $('note-del').onclick = async () => {
    if (!cur || !await askConfirm(named('note', title.value), 'It is removed from every device.', 'Delete')) return;
    const id = cur; clearTimeout(timer); timer = 0; while (saving) await saving;   // R666: a save arriving after the delete made the note again
    try { await api('/api/notes/delete', { id }); if (cur === id) { clearTimeout(timer); timer = 0; cur = null; show(false); } await load(); } catch (e) { say(e.message, true); }
  };
  matchMedia('(max-width:768px)').addEventListener('change', () => show(!edit.hidden));
})();

// R401: typing # in the message box opens a note picker; the pick becomes a note chip and the #word is removed.
if ($('notes-btn')) (function () {
  const t = $('text'), box = document.createElement('div'); box.id = 'npick'; box.setAttribute('role', 'listbox'); box.hidden = true;
  $('send').prepend(box);
  let items = [], sel = 0, at = -1, reqN = 0, qT = 0;
  const st = document.createElement('style');
  st.textContent = '#npick{display:flex;flex-direction:column;max-height:40vh;overflow:auto;border:1px solid var(--line,#8884);border-radius:8px;margin:0 0 8px;background:var(--view,inherit)}#npick button{display:block;width:100%;text-align:left;border:0;background:none;color:inherit;padding:8px 16px;font:inherit;cursor:pointer;min-height:40px}#npick button small{display:block;opacity:.7;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}#npick button[aria-selected=true]{background:var(--sel,#8882)}#npick p{margin:0;padding:8px 16px;opacity:.7}#chips .chip.note b,#chips .chip.file b{font-weight:normal}';
  document.head.append(st);
  const hide = () => { box.hidden = true; at = -1; items = []; t.removeAttribute('aria-activedescendant'); };
  const token = () => {   // the #word right before the cursor, or null
    const pos = t.selectionStart; if (pos !== t.selectionEnd) return null;
    const m = /(^|\s)#([^\s#]{0,40})$/.exec(t.value.slice(0, pos));
    return m ? { start: pos - m[2].length - 1, q: m[2] } : null;
  };
  function paint() {
    box.replaceChildren();
    if (!items.length) { const p = document.createElement('p'); p.textContent = 'No note matches.'; box.append(p); }
    items.forEach((n, k) => {
      const b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', 'option'); b.setAttribute('aria-selected', String(k === sel));
      b.id = 'npick-' + k;
      b.textContent = n.title || 'Untitled'; const sm = document.createElement('small'); sm.textContent = n.summary || n.preview; b.append(sm);
      b.onmousedown = e => e.preventDefault();   // keep the focus (and the keyboard) in the message box
      b.onclick = () => pick(k); box.append(b);
    });
    box.hidden = false;
    const cur = box.querySelector('[aria-selected=true]'); if (cur) cur.scrollIntoView({ block: 'nearest' });
    if (cur) { t.setAttribute('aria-activedescendant', cur.id); t.setAttribute('aria-controls', 'npick'); } else t.removeAttribute('aria-activedescendant');   // R686
  }
  async function update() {
    const tk = token(); if (!tk) { hide(); return; }
    at = tk.start; const n = ++reqN;
    let d; try { const r = await fetch('/api/notes?q=' + encodeURIComponent(tk.q), { headers: hdr() }); d = await r.json(); if (!r.ok) throw 0; } catch (e) { hide(); return; }
    if (n !== reqN || !token()) return;   // a newer keystroke already asked
    items = (d.notes || []).slice(0, 8); sel = 0; paint();
  }
  async function pick(k) {
    const n = items[k], tk = token(); if (!n || !tk) { hide(); return; }
    hide(); t.focus();
    t.setRangeText('', tk.start, t.selectionStart, 'end'); t.dispatchEvent(new Event('input'));
    await attachNote(n.id);
  }
  t.addEventListener('input', () => { clearTimeout(qT); if (!token()) { hide(); return; } qT = setTimeout(update, 120); });
  t.addEventListener('click', () => { if (!box.hidden && !token()) hide(); });
  t.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== t) hide(); }, 150));
  document.addEventListener('keydown', e => {
    if (box.hidden || e.target !== t || e.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); e.stopImmediatePropagation(); if (items.length) { sel = (sel + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length; paint(); } }
    else if ((e.key === 'Enter' || e.key === 'Tab') && items.length) { e.preventDefault(); e.stopImmediatePropagation(); pick(sel); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); hide(); }
  }, true);
})();

// ── R396: offline support ──────────────────────────────────────────────
// A header tag says when the link is down; messages sent meanwhile wait in an outbox (localStorage) and go out,
// in order, when it is back. Each carries an id, so a resend after a lost answer never runs a message twice.
// The draft survives a reload. The service worker (sw.js) keeps the page and the last chats readable offline.
var stallT = 0, wakeNap = null, outbox = [];
const OUTBOX_KEY = 'aurora_web_outbox', DRAFT_KEY = 'aurora_web_draft', OUTBOX_MAX_BYTES = 2_000_000;
try { outbox = JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]'); if (!Array.isArray(outbox)) outbox = []; } catch (e) { outbox = []; }
const netTag = document.createElement('span'); netTag.className = 'tag'; netTag.id = 'net'; netTag.setAttribute('role', 'status'); netTag.hidden = true;
$('model').after(netTag);
let netNow = 'ok';
function netState(st) {
  netNow = st || netNow;
  const parts = [];
  if (netNow === 'offline') parts.push('offline'); else if (netNow === 'reconnecting') parts.push('reconnecting…');
  if (outbox.length) parts.push(outbox.length + ' waiting to send');
  netTag.textContent = parts.join(' · '); netTag.hidden = !parts.length; netTag.dataset.state = netNow;
  document.documentElement.classList.toggle('offline', netNow !== 'ok');
}
function nap(ms) { return new Promise(r => { const t = setTimeout(done, ms); function done() { clearTimeout(t); wakeNap = null; r(); } wakeNap = done; }); }
const wake = () => { if (wakeNap) wakeNap(); };
addEventListener('online', () => { wake(); flushOutbox(); });
addEventListener('offline', () => netState('offline'));
document.addEventListener('visibilitychange', () => { if (!document.hidden) { wake(); flushOutbox(); } });
function newId() {
  const r = (self.crypto && crypto.randomUUID) ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2);
  return r.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64);
}
function saveOutbox() {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox)); return true; } catch (e) { return false; }
}
function toOutbox(item) {
  if (JSON.stringify(item).length > OUTBOX_MAX_BYTES) { note('offline: this message (with its pictures) is too big to keep until the connection is back; it stays in the box', true); return false; }
  outbox.push(item);
  if (!saveOutbox()) { outbox.pop(); note('offline: no room to keep this message; it stays in the box', true); return false; }
  paintOutbox(); netState(); return true;
}
function paintOutbox() {
  log.querySelectorAll('.msg.pending').forEach(e => { if (!outbox.some(o => o.id === e.dataset.oid)) e.remove(); });
  for (const o of outbox) if (!log.querySelector('.msg.pending[data-oid="' + o.id + '"]')) {
    const d = add('msg user pending', o.text + (o.images && o.images.length ? '  [' + o.images.length + ' picture' + (o.images.length > 1 ? 's' : '') + ']' : '') + (o.note_ids && o.note_ids.length ? '  [' + o.note_ids.length + ' note' + (o.note_ids.length > 1 ? 's' : '') + ']' : '') + (o.files && o.files.length ? '  [' + o.files.length + ' file' + (o.files.length > 1 ? 's' : '') + ']' : ''));
    d.dataset.oid = o.id; d.title = 'waiting for the connection';
    stick = true; requestAnimationFrame(() => d.scrollIntoView({ block: 'end' }));   // R675
  }
}
async function sendNow(item) {   // 'ok' | 'net' (no answer: keep it) | 'busy' (queue full: keep it) | 'refused' (said why)
  let r;
  mySent.add(item.id);
  try { r = await fetch('/api/send', { method: 'POST', headers: hdr(), body: JSON.stringify({ text: item.text, images: item.images || [], image_paths: item.image_paths || [], note_ids: item.note_ids || [], files: item.files || [], client_id: item.id, temperature: pageTemperature() }) }); }
  catch (e) { netState('offline'); return 'net'; }
  netState('ok');                 // any answer proves the link is up, even while the old stream has not noticed yet
  if (r.ok) return 'ok';
  const d = await r.json().catch(() => ({}));
  if (r.status >= 500) return 'net';
  note(d.error || 'HTTP ' + r.status, true);
  if (r.status === 409 || r.status === 401 || r.status === 429) return 'busy';   // R669: a refused token or a lock-out passes: the message is kept
  return 'refused';
}
let flushing = false;
async function flushOutbox() {
  if (flushing || !outbox.length) return;
  flushing = true;
  try {
    while (outbox.length) {
      const res = await sendNow(outbox[0]);
      if (res === 'net' || res === 'busy') break;   // busy: a full queue frees up when a turn ends ('done' flushes again)
      const o = outbox.shift(); saveOutbox(); paintOutbox();   // sent, or refused for good (the reason is on screen)
      if (res === 'refused' && o.text) {   // R683: its words go back to the box instead of being lost
        const t = $('text'); t.value = t.value.trim() ? t.value + '\n\n' + o.text : o.text; t.dispatchEvent(new Event('input'));
        if ((o.images || []).length || (o.files || []).length) note('its pictures and files need attaching again', true);
      }
    }
  } finally { flushing = false; netState(); }
}
function saveDraft() {
  if (editMode) return;   // R691: an edit of an old message never replaces the saved draft
  try { const v = $('text').value; if (v) localStorage.setItem(DRAFT_KEY, v); else localStorage.removeItem(DRAFT_KEY); } catch (e) {}
}
$('text').addEventListener('input', saveDraft);
{ const d = (() => { try { return localStorage.getItem(DRAFT_KEY); } catch (e) { return null; } })();
  if (d && !$('text').value) { $('text').value = d; $('text').dispatchEvent(new Event('input')); } }
paintOutbox(); netState();
{ const st = document.createElement('style'); st.textContent = '.msg.pending{opacity:.55;border-style:dashed}#net[data-state=offline]{color:var(--bad,#b3261e)}'; document.head.append(st); }
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => {});

// ── R397: OpenRouter prices ────────────────────────────────────────────
const usd = v => v == null ? '?' : '$' + (v >= 10 ? v.toFixed(0) : v >= 1 ? v.toFixed(2).replace(/\.?0+$/, '') : String(+v.toFixed(3)));
function priceText(p) { return (p.in === 0 && p.out === 0) ? 'free' : usd(p.in) + ' / ' + usd(p.out) + ' per M'; }
function priceTitle(p) { return 'input ' + usd(p.in) + ', output ' + usd(p.out) + (p.cache_read != null ? ', cache read ' + usd(p.cache_read) : '') + ' per million tokens' + (p.at ? '; updated ' + ago(p.at) : ''); }
function ago(t) {
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 129600 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago';
}
async function refreshPrices() { return post('/api/prices/refresh', {}); }   // the server says what changed (a notify), or why not

// ── R400: language for voice, and reading replies aloud ────────────────
// One setting (Settings → Appearance → Language, R431; English by default, per browser) drives both the microphone (whisper is told the
// language instead of guessing) and the 🔊 button under each reply, which uses the device's own voices (speechSynthesis).
const LANGS = [['en-GB', 'English (UK)'], ['en-US', 'English (US)'], ['pt-PT', 'Português (Portugal)'], ['pt-BR', 'Português (Brasil)'],
               ['es-ES', 'Español'], ['fr-FR', 'Français'], ['de-DE', 'Deutsch'], ['it-IT', 'Italiano']];
const LANG_KEY = 'aurora_web_lang', READ_KEY = 'aurora_web_read_aloud';
function readAloud() { try { return localStorage.getItem(READ_KEY) === '1'; } catch (e) { return false; } }
function voiceLang() { try { const v = localStorage.getItem(LANG_KEY); if (LANGS.some(l => l[0] === v)) return v; } catch (e) {} return 'en-GB'; }
const canSpeak = 'speechSynthesis' in window && 'SpeechSynthesisUtterance' in window;
{ const anchor = $('hide-tools') && $('hide-tools').closest('label');
  if (anchor) {
    const wrap = document.createElement('label'); wrap.className = 'opt lang-opt'; wrap.htmlFor = 'voice-lang'; wrap.textContent = 'Language ';
    const sel = document.createElement('select'); sel.id = 'voice-lang'; sel.className = 'sel'; sel.title = 'Used by the microphone and by Read aloud';
    for (const [v, t] of LANGS) { const o = document.createElement('option'); o.value = v; o.textContent = t; sel.append(o); }
    sel.value = voiceLang();
    sel.onchange = () => { try { localStorage.setItem(LANG_KEY, sel.value); } catch (e) {} stopSpeaking(); };
    const card = G('voice-card');   // R638: on the Chat page these are rows of the Voice card
    const row = (title, desc) => { const t = document.createElement('span'), d = document.createElement('span'); t.className = 'st'; d.className = 'sd'; t.textContent = title; d.textContent = desc; t.append(d); return t; };
    if (card) { wrap.className = 'set-item'; wrap.replaceChildren(row('Language', 'Microphone and reading aloud'), sel); card.append(wrap); }
    else { wrap.append(sel); anchor.after(wrap); }
    if (canSpeak) {
      const ra = document.createElement('label'); ra.className = 'opt'; ra.title = 'Speak each new reply when it finishes';
      const cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = 'read-aloud'; cb.checked = readAloud();
      cb.onchange = () => { try { localStorage.setItem(READ_KEY, cb.checked ? '1' : '0'); } catch (e) {} if (!cb.checked) stopSpeaking(); };
      if (card) { ra.className = 'opt set-item'; ra.title = ''; cb.setAttribute('role', 'switch'); ra.append(row('Read replies aloud', 'Speak each new reply when it finishes'), cb); }
      else ra.append(cb, document.createTextNode(' Read replies aloud'));
      wrap.after(ra);
    }
  }
  const st = document.createElement('style');
  st.textContent = '.lang-opt{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.lang-opt select{max-width:100%}'
    + '.speak{border:0;background:none;color:var(--dim,#888);cursor:pointer;font:inherit;padding:4px 8px;min-height:32px;align-self:flex-start}'
    + '.speak[aria-pressed=true]{color:var(--accent-fg,inherit);background:var(--accent,#333);border-radius:999px}'
    + '@media (pointer:coarse){.speak{min-height:44px;min-width:44px}}';
  document.head.append(st);
}
function speakableText(els) {   // prose only: code blocks, tables and tool output are skipped, the reader would spell them out
  return els.map(el => { const c = el.cloneNode(true); c.querySelectorAll('pre,table,.speak,button,.tool').forEach(x => x.remove()); return c.textContent; })
    .join('\n').replace(/https?:\/\/\S+/g, 'link').replace(/[*_#>`|]+/g, ' ').replace(/[ \t]+/g, ' ').replace(/\n{2,}/g, '\n').trim();
}
function chunks(text, max = 220) {   // long utterances get cut off on some browsers: speak sentence-sized pieces in order
  const out = []; let cur = '';
  for (const part of text.split(/(?<=[.!?;:])\s+|\n+/)) {
    if ((cur + ' ' + part).length > max && cur) { out.push(cur); cur = part; } else cur = cur ? cur + ' ' + part : part;
    while (cur.length > max) { const k = cur.lastIndexOf(' ', max) > 40 ? cur.lastIndexOf(' ', max) : max; out.push(cur.slice(0, k)); cur = cur.slice(k).trim(); }
  }
  if (cur) out.push(cur);
  return out;
}
let speakingBtn = null;
function stopSpeaking() {
  if (canSpeak) speechSynthesis.cancel();
  if (speakingBtn) { speakingBtn.setAttribute('aria-pressed', 'false'); paintSpeak(speakingBtn, false); speakingBtn = null; }
}
function pickVoice(lang) {
  const vs = speechSynthesis.getVoices(), base = lang.split('-')[0];
  return vs.find(v => v.lang === lang) || vs.find(v => v.lang.replace('_', '-').toLowerCase() === lang.toLowerCase())
    || vs.find(v => v.lang.toLowerCase().startsWith(base)) || null;
}
function speak(text, btn) {
  stopSpeaking();
  if (!canSpeak || !text) return;
  const lang = voiceLang(), voice = pickVoice(lang), parts = chunks(text);
  speakingBtn = btn || null;
  if (btn) { btn.setAttribute('aria-pressed', 'true'); paintSpeak(btn, true); }
  parts.forEach((t, k) => {
    const u = new SpeechSynthesisUtterance(t); u.lang = lang; if (voice) u.voice = voice;
    if (k === parts.length - 1) u.onend = u.onerror = () => { if (speakingBtn === btn) stopSpeaking(); };
    speechSynthesis.speak(u);
  });
}
function paintSpeak(b, on) {   // R436: the chat page draws it like the other reply actions; the other pages keep the glyph
  if (!b.classList.contains('act')) { b.textContent = on ? '■' : '🔊'; return; }
  const n = actBtn(on ? 'Stop' : 'Read aloud', '', on ? ICON_STOP : ICON_SPEAK); b.replaceChildren(...n.childNodes);
}
// After a turn: one button under its reply that reads every reply part since the last user message.
function speakButton(isLive, only) {
  if (!canSpeak) return;
  let els = [];
  if (only) els = [only];
  else { for (let n = (lastUser && lastUser.parentNode === log) ? lastUser.nextSibling : null; n; n = n.nextSibling) if (n.classList && n.classList.contains('reply')) els.push(n); }
  if (!els.length) return;
  const last = els[els.length - 1];
  if (last.nextSibling && last.nextSibling.classList && last.nextSibling.classList.contains('speak')) return;
  const b = document.createElement('button'); b.type = 'button'; b.className = window.AURORA_CHAT ? 'btn act speak' : 'speak'; paintSpeak(b, false);
  b.title = 'Read aloud'; b.setAttribute('aria-label', 'Read this reply aloud'); b.setAttribute('aria-pressed', 'false');
  b.onclick = () => { if (speakingBtn === b) stopSpeaking(); else speak(speakableText(els), b); };
  last.after(b);
  if (isLive && readAloud()) speak(speakableText(els), b);
}
if (canSpeak) { speechSynthesis.getVoices(); speechSynthesis.onvoiceschanged = () => {}; addEventListener('pagehide', stopSpeaking); }

// R413: a file in workspace/input (R432; was uploads) or workspace/outputs, fetched with the token (an <img src> cannot send it)
async function fileBlob(kind, name, thumb, view) {
  const r = await fetch('/api/files/file?kind=' + kind + '&name=' + encodeURIComponent(name) + (thumb ? '&thumb=1' : view ? '&view=1' : ''), { headers: hdr() }).catch(() => null);
  return !r ? undefined : r.ok ? r.blob() : null;   // R693: undefined = no connection, null = not there
}
const shortName = n => n.replace(/^\d{8}-\d{6}-[0-9a-f]{8}-/, '');
async function downloadFile(kind, name, as) {
  const b = await fileBlob(kind, name, false); if (!b) return note(shortName(name) + ': not found', true);
  const a = document.createElement('a'); a.href = URL.createObjectURL(b); a.download = as || shortName(name); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}
// R414: a type for every file, by extension: what the row icon says and what the preview shows
const FILE_TYPES = [
  ['image', '🖼️', 'Picture', /\.(png|jpe?g|gif|webp)$/i], ['pdf', '📕', 'PDF', /\.pdf$/i],
  ['markdown', '📝', 'Markdown', /\.(md|markdown)$/i], ['document', '📄', 'Document', /\.(docx|odt|rtf)$/i],
  ['document', '📊', 'Spreadsheet', /\.(xlsx|ods)$/i], ['document', '📽️', 'Slides', /\.(pptx|odp)$/i],
  ['text', '📊', 'Table', /\.(csv|tsv)$/i], ['audio', '🎵', 'Audio', /\.(mp3|wav|ogg|oga|m4a|aac|flac|opus)$/i],
  ['video', '🎬', 'Video', /\.(mp4|m4v|webm|mov)$/i], ['other', '🎵', 'Audio', /\.(wma|aiff?)$/i], ['other', '🎬', 'Video', /\.(mkv|avi)$/i], ['html', '🌐', 'Web page', /\.html?$/i],
  ['text', '💻', 'Code', /\.(py|js|ts|swift|sh|c|h|cpp|java|go|rs|sql|css|svg|xml|json|ya?ml|toml|ini)$/i],
  ['text', '📃', 'Text', /\.(txt|log)$/i],
];
function fileType(name) {
  for (const [kind, icon, label, re] of FILE_TYPES) if (re.test(name)) return { kind, icon, label };
  const ext = (name.match(/\.([A-Za-z0-9]+)$/) || [])[1];
  return { kind: 'text', icon: '📎', label: ext ? ext.toUpperCase() : 'File' };
}
const urls = [];   // blob URLs of the open preview, revoked when it closes
// R419: Prev/Next walk the Files list of the same kind (Input or Outputs), in its order, wrapping at the ends
let pvNav = { kind: null, names: [], i: -1 }, pvSeq = 0, pvListSeq = 0;
async function pvList(kind, name) {
  const my = ++pvListSeq;
  pvNav = { kind, names: [], i: -1 };   // until the list arrives Prev/Next do nothing (never the previous file's list)
  const d = await getJSON('/api/files?kind=' + kind);
  if (my !== pvListSeq) return;         // a newer preview has asked for its own list
  const names = d && d.files ? d.files.map(u => u.name) : [];
  pvNav = { kind, names, i: names.indexOf(name) };
  for (const id of ['pv-prev', 'pv-next']) if ($(id)) $(id).hidden = names.length < 2 || pvNav.i < 0;
}
function pvStep(d) {
  const n = pvNav.names.length; if (n < 2 || pvNav.i < 0 || !$('preview').open) return;
  pvNav.i = (pvNav.i + d + n) % n; previewFile(pvNav.kind, pvNav.names[pvNav.i], true);
}
async function previewFile(kind, name, stepping) {   // R414: picture, PDF, audio, video, markdown, text or an office file's text
  const dlg = $('preview'); if (!dlg) return;
  const seq = ++pvSeq;   // a fast run of Next presses: only the newest file may fill the body
  if (!stepping && $('pv-prev')) { $('pv-prev').hidden = $('pv-next').hidden = true; pvList(kind, name); }
  const body = $('pv-body'), t = fileType(name);
  body.replaceChildren(); urls.splice(0).forEach(URL.revokeObjectURL);
  $('pv-h').textContent = shortName(name); $('pv-dl').onclick = () => downloadFile(kind, name);
  if (!dlg.open) dlg.showModal();
  const wait = document.createElement('p'); wait.className = 'sec'; wait.textContent = 'Loading…'; body.append(wait);
  let el, got = null;
  // HTML files: rendered in a sandboxed frame (opaque origin: it cannot read the token or call the API); Source toggles the code
  const src = $('pv-src'), asHtml = t.kind === 'html' && !(src && src.dataset.on === name);
  if (src) { src.hidden = t.kind !== 'html'; src.textContent = asHtml ? 'Source' : 'Preview';
    src.onclick = () => { src.dataset.on = asHtml ? name : ''; previewFile(kind, name, true); }; }
  if (asHtml) {
    const b = got = await fileBlob(kind, name, false, true);
    if (seq !== pvSeq) return;   // R693: no address is made for a file no longer shown
    if (b) {
      const u = URL.createObjectURL(new Blob([b], { type: 'text/html' })); urls.push(u);
      el = document.createElement('iframe'); el.setAttribute('sandbox', 'allow-popups'); el.src = u; el.className = 'pv-pdf pv-html'; el.title = shortName(name);
    }
  } else if (t.kind === 'other') {   // R685: a format this browser cannot show: no fetch, just the download
    el = document.createElement('p'); el.className = 'empty'; el.textContent = 'No preview for this file. Download it to open it.';
  } else if (['image', 'pdf', 'audio', 'video'].includes(t.kind)) {
    const b = got = await fileBlob(kind, name, false, true);
    if (seq !== pvSeq) return;   // R693: no address is made for a file no longer shown
    if (b) {
      const u = URL.createObjectURL(b); urls.push(u);
      el = document.createElement(t.kind === 'image' ? 'img' : t.kind === 'pdf' ? 'iframe' : t.kind);
      el.src = u; el.className = 'pv-' + t.kind;
      if (t.kind === 'image') el.alt = shortName(name); else if (t.kind === 'pdf') el.title = shortName(name); else el.controls = true;
    }
  } else {
    const r = await fetch('/api/files/file?kind=' + kind + '&name=' + encodeURIComponent(name) + '&text=1', { headers: hdr() }).catch(() => null);
    const d = r ? await r.json().catch(() => ({})) : {};
    if (r && r.ok) {
      el = document.createElement('div');
      if (d.kind === 'markdown') { el.className = 'msg md pv-md'; mdRender(el, d.text); }
      else { el = document.createElement('pre'); el.className = 'pv-text'; el.textContent = d.text; }
      if (seq !== pvSeq) return;
      if (d.cut) { const c = document.createElement('p'); c.className = 'sec'; c.textContent = 'Only the first part is shown. Download for the whole file.'; body.append(c); }
    } else {
      el = document.createElement('p'); el.className = 'empty'; el.textContent = !r ? 'Offline: the file could not be loaded.' : (d.error ? 'No preview: ' + d.error + '.' : 'No preview for this file.') + ' Download it to open it.';
    }
  }
  if (seq !== pvSeq) return;
  wait.remove();
  if (!el) { el = document.createElement('p'); el.className = 'empty'; el.textContent = got === undefined ? 'Offline: the file could not be loaded.' : 'File not found.'; }
  body.prepend(el);
}
if ($('preview')) {
  const dlg = $('preview');
  $('pv-close').onclick = () => dlg.close();
  dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });
  dlg.addEventListener('close', () => { pvSeq++; if ($('pv-src')) $('pv-src').dataset.on = ''; $('pv-body').replaceChildren(); urls.splice(0).forEach(URL.revokeObjectURL); });
  if ($('pv-prev')) {
    $('pv-prev').onclick = () => pvStep(-1); $('pv-next').onclick = () => pvStep(1);
    dlg.addEventListener('keydown', e => {   // R419: ← / → step; not while a player or a text field has the keys
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.target.closest('audio, video, input, textarea, select, iframe')) return;
      e.preventDefault(); pvStep(e.key === 'ArrowLeft' ? -1 : 1);
    });
  }
}
function fileIcon(kind, name, u) {   // a real thumbnail for pictures and PDFs, else the type's icon
  const th = document.createElement('span'), t = fileType(name);
  th.className = 'fl-thumb t-' + t.kind; th.textContent = t.icon; th.setAttribute('aria-hidden', 'true');
  if (t.kind === 'image' || t.kind === 'pdf') whenSeen(th, () => fileBlob(kind, name, true).then(b => { if (b) { const im = document.createElement('img'); im.alt = ''; showBlob(im, b); th.replaceChildren(im); } }));
  return th;
}
// R685: a long list fetches the thumbnails that are looked at; a drawn picture no longer needs its blob URL
function whenSeen(el, run) {
  if (!window.IntersectionObserver) return run();
  const o = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { o.disconnect(); run(); } }, { rootMargin: '200px' }); o.observe(el);
}
function showBlob(im, b) { const u = URL.createObjectURL(b); im.onload = im.onerror = () => URL.revokeObjectURL(u); im.src = u; }
// R413: a reply that names a file in workspace/outputs (or input; an older chat's uploads path is the same folder, R432) shows it under the text: a picture inline,
// anything else as a file card (R414) that opens the preview
const WS_RE = /(?:~|\/[^\s`'"()]*?)\/\.aurora\/workspace\/(input|uploads|outputs)\/([^\s`'"()<>\]\[\/]+)/g;
function showWorkspaceFiles(el, raw) {
  const seen = new Set(), box = document.createElement('div'); box.className = 'out-imgs';
  for (const m of String(raw || '').matchAll(WS_RE)) {
    const kind = m[1] === 'uploads' ? 'input' : m[1], name = m[2].replace(/[.,;:!?]+$/, ''), key = kind + '/' + name;
    if (seen.has(key)) continue; seen.add(key);
    const t = fileType(name);
    if (t.kind === 'image') {
      const cell = document.createElement('div'); cell.className = 'out-img';
      const dl = document.createElement('button'); dl.className = 'btn'; dl.type = 'button'; dl.textContent = 'Download'; dl.onclick = () => downloadFile(kind, name);
      fileBlob(kind, name, false, true).then(b => { if (!b) return; const im = document.createElement('img'); im.alt = shortName(name); showBlob(im, b);
        const see = document.createElement('button'); see.type = 'button'; see.className = 'out-see'; see.title = 'Preview ' + shortName(name); see.setAttribute('aria-label', see.title); see.onclick = () => previewFile(kind, name); see.append(im); cell.prepend(see); });   // R685: opens from the keyboard too
      cell.append(dl); box.append(cell);
    } else {
      const card = document.createElement('button'); card.type = 'button'; card.className = 'file-card'; card.title = 'Preview ' + shortName(name);
      const nm = document.createElement('span'); nm.className = 'fc-name'; nm.textContent = shortName(name);
      const ty = document.createElement('span'); ty.className = 'sec'; ty.textContent = t.label;
      const tx = document.createElement('span'); tx.className = 'fc-txt'; tx.append(nm, ty);
      card.append(fileIcon(kind, name), tx); card.onclick = () => previewFile(kind, name); box.append(card);
    }
  }
  el.querySelector(':scope > .out-imgs')?.remove();
  if (box.childElementCount) el.append(box);
}
// R414: row actions are an icon plus a label; a phone shows the icon only, so the name keeps the room
const ICON_DL = '<path d="M12 4v11M7 10l5 5 5-5"/><path d="M5 19h14"/>', ICON_DEL = '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>';
function actBtn(label, aria, paths) {
  const b = document.createElement('button'); b.className = 'btn act'; b.type = 'button'; b.title = aria; b.setAttribute('aria-label', aria);
  b.append(new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths + '</svg>', 'image/svg+xml').documentElement);
  const t = document.createElement('span'); t.textContent = label; b.append(t); return b;
}
// R408: the Files dialog (R414; was Uploads; R432: its tabs are Input and Outputs) lists the saved files and deletes them one by one
if ($('files-btn')) (function () {
  const dlg = $('files'), list = $('fl-list');
  let kind = 'input';   // R413: the dialog browses workspace/input (R432) or workspace/outputs
  const DESC = { input: 'Files you attached, saved so Aurora can open them. Deleted automatically after 30 days.',
                 outputs: 'Files Aurora made for you. Kept until you delete them.' };
  const size = n => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
  const when = s => { const d = new Date(s * 1000), now = new Date();
    return d.toDateString() === now.toDateString() ? 'today ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: 'numeric', month: 'short', year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' }); };
  let asked = 0;
  const say_ = t => { const p = document.createElement('p'); p.className = 'empty'; p.textContent = t; return p; };
  async function load() {
    const mine = ++asked, k0 = kind;
    $('fl-desc').textContent = DESC[kind];
    if (list.dataset.kind !== k0) { list.replaceChildren(say_('Loading…')); $('fl-all').hidden = true; }   // R685: never the other tab's files
    list.setAttribute('aria-busy', 'true');
    const d = await getJSON('/api/files?kind=' + k0); if (mine !== asked) return;   // R655: a slower, older list never replaces a newer one
    list.removeAttribute('aria-busy');
    if (!d) { if (list.dataset.kind !== k0) { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn'; b.textContent = 'Try again'; b.onclick = load; list.replaceChildren(say_('Could not load the files.'), b); } return; }
    list.textContent = ''; list.dataset.kind = k0;
    $('fl-all').hidden = !d.files.length;
    if (!d.files.length) { list.append(say_(kind === 'outputs' ? 'Nothing created yet.' : 'Nothing attached.')); return; }
    for (const u of d.files) {
      const row = document.createElement('div'); row.className = 'fl-row';
      const open = document.createElement('button'); open.type = 'button'; open.className = 'fl-open'; open.title = 'Preview';
      const nm = document.createElement('span'); nm.className = 'fl-name'; nm.textContent = shortName(u.name); nm.title = u.path;
      const meta = document.createElement('span'); meta.className = 'sec'; meta.textContent = fileType(u.name).label + ' · ' + size(u.size) + ' · ' + when(u.mtime);
      const txt = document.createElement('span'); txt.className = 'fl-txt'; txt.append(nm, meta);   // name over type/size/date, so a phone shows the name
      open.append(fileIcon(kind, u.name), txt); open.onclick = () => previewFile(kind, u.name);
      const k = kind;
      const del = actBtn('Delete', 'Delete ' + nm.textContent, ICON_DEL);
      del.onclick = async () => { if (!await askConfirm(k === 'outputs' ? 'Delete created file' : 'Delete attached file', 'Delete ' + nm.textContent + '?' + (k === 'input' ? ' The agent can no longer open it.' : ''), 'Delete')) return; if (await post('/api/files/delete', { name: u.name, kind: k })) load(); };
      const dl = actBtn('Download', 'Download ' + nm.textContent, ICON_DL);
      dl.onclick = () => downloadFile(k, u.name, nm.textContent);
      row.append(open, dl, del); list.append(row);
    }
  }
  $('files-btn').onclick = async () => { if (isPhone()) sidebar(false); if (panelDlg === dlg || !(await openPanel(dlg, 'Files'))) return; await load(); };
  $('fl-close').onclick = () => dlg.close();
  dlg.addEventListener('click', e => { if (e.target === dlg && !dlg.classList.contains('panel')) dlg.close(); });   // R411: a tap outside the frame closes it
  dlg.addEventListener('close', () => { delete list.dataset.kind; list.replaceChildren(); panelGone(dlg); });   // closed: its thumbnails are let go
  $('fl-all').onclick = async () => { const K = kind === 'input' ? 'attached' : 'created'; if (!await askConfirm('Delete all ' + K + ' files', 'Delete every ' + K + ' file?' + (kind === 'input' ? ' Aurora can no longer open them.' : ''), 'Delete all')) return; if (await post('/api/files/delete_all', { kind })) load(); };
  document.querySelectorAll('#fl-tabs .tab').forEach(t => t.onclick = () => {
    kind = t.dataset.kind; document.querySelectorAll('#fl-tabs .tab').forEach(o => o.setAttribute('aria-selected', String(o === t))); load(); });
})();

// R418: on the chat page Notes and Files take the place of the chat (no overlay) and New Chat reads Back to chat;
// the other pages keep them as dialogs. Leaving Notes saves the open note first.
var panelDlg = null, panelBack = null, panelOpener = null;
async function openPanel(dlg, name, back) {
  if (!window.AURORA_CHAT) { if (!dlg.open) dlg.showModal(); return true; }
  const from = document.activeElement;
  if (panelDlg && panelDlg !== dlg && !(await closePanel())) return false;
  const main = document.querySelector('.main');
  if (dlg.parentNode !== main) main.querySelector('header').after(dlg);
  dlg.classList.add('panel'); panelDlg = dlg; panelBack = back || (async () => { dlg.close(); return true; });
  if (!dlg.open) dlg.show();
  panelOpener = from;
  dlg.tabIndex = -1; dlg.focus({ preventScroll: true });   // R437: no field focused (and no phone keyboard) on open; R679: the keyboard is in the panel
  document.body.dataset.panel = name;
  const nc = $('new-chat'); if (!nc._kids) nc._kids = [...nc.childNodes];
  const arrow = icon('M15 6l-6 6 6 6'); arrow.setAttribute('width', 20); arrow.setAttribute('height', 20);
  nc.replaceChildren(arrow, ' Back to chat');
  const t = $('chat-title'); if (t) { if (t.dataset.chat == null) t.dataset.chat = t.textContent; t.textContent = name; }
  syncLayer();
  return true;
}
// R419: Esc closes the top layer only: a menu or a dialog first (the browser closes a modal one), then Notes/Files go back to chat
let escPopup = false;
addEventListener('keydown', e => { if (e.key === 'Escape') escPopup = !!document.querySelector('#model-menu, #skills-list:not([hidden]), #cnotes-list:not([hidden]), dialog[open]:modal'); }, true);
document.addEventListener('keydown', async e => {
  if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || escPopup || !panelDlg) return;
  if (e.target.closest && e.target.closest('form.nm')) return;   // an inline rename box takes its own Esc
  e.preventDefault(); if (await closePanel()) $('text').focus();
});
async function closePanel() { if (!panelDlg) return true; const ok = await panelBack(); return !!ok; }
function panelGone(dlg) {
  if (dlg !== panelDlg) return;
  panelDlg = panelBack = null; delete document.body.dataset.panel; dlg.classList.remove('panel');
  const nc = $('new-chat'); if (nc._kids) { nc.replaceChildren(...nc._kids); nc._kids = null; }
  const t = $('chat-title'); if (t && t.dataset.chat != null) { t.textContent = t.dataset.chat; delete t.dataset.chat; }
  const back = panelOpener;
  setTimeout(() => {   // R679: back to what opened it
    const a = document.activeElement; if (panelDlg || (a && a !== document.body && !dlg.contains(a))) return;
    const seen = e => e && e !== document.body && e.isConnected && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
    const to = [back, isPhone() ? $('sb-toggle') : $('text')].find(seen); if (to) to.focus({ preventScroll: true });
  }, 0);
  syncLayer();
}
// R679: on a phone the Back button closes the drawer or the panel instead of leaving the app. One history entry covers both.
var layerOn = false, layerBack = '', layerT = 0;
function syncLayer() {
  if (!window.AURORA_CHAT) return;
  clearTimeout(layerT); layerT = setTimeout(() => {
    if (layerBack) return;
    const want = isPhone() && (!document.body.classList.contains('sb-closed') || !!panelDlg);
    if (want && !layerOn) { layerOn = true; history.pushState({ ...(history.state || {}), layer: 1 }, ''); }
    else if (!want && layerOn) { layerOn = false; if (history.state && history.state.layer) { layerBack = location.href; history.back(); } }
  }, 0);
}
addEventListener('popstate', e => {
  if (layerBack) { history.replaceState(history.state, '', layerBack); layerBack = ''; return syncLayer(); }   // our own step back: the address stays
  if (!layerOn || (e.state && (e.state.layer || e.state.more))) return;
  layerOn = false;
  if (!document.body.classList.contains('sb-closed')) return sidebar(false);
  const sh = document.getElementById('nshell');
  if (panelDlg && panelDlg.id === 'notes' && sh && sh.classList.contains('editing')) { $('note-back').click(); return syncLayer(); }   // the list first
  closePanel().then(() => setTimeout(syncLayer, 50));
});
// R429: Edit models (in the model menu, R430) edits config.yaml / config.local.yaml as YAML only; the R423 form is gone.
// R427: secrets are shown as «hidden» and put back by the server; the text is validated before it is saved.
var openModels = null;
if (G('models')) (function () {
  const dlg = $('models'), ta = $('cfg-text'), gut = $('cfg-gutter'), msg = $('cfg-msg');
  let view = '', files = {}, loaded = '';
  const say = (t, cls) => { msg.textContent = t; msg.className = 'sec' + (cls ? ' ' + cls : ''); };
  let rows_ = 0;
  const gutter = () => { const n = ta.value.split('\n').length; if (n !== rows_ || !gut.textContent) { rows_ = n; let g = ''; for (let i = 1; i <= n; i++) g += i + '\n'; gut.textContent = g; } gut.scrollTop = ta.scrollTop; };
  ta.addEventListener('input', () => { gutter(); say(ta.value === loaded ? '' : 'Not saved. Validate checks it; Save checks it, keeps a backup and writes it.'); });
  ta.addEventListener('scroll', () => { gut.scrollTop = ta.scrollTop; });
  ta.addEventListener('keydown', e => { if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); ta.setRangeText('  ', ta.selectionStart, ta.selectionEnd, 'end'); gutter(); } });
  const dirty = () => !!view && ta.value !== loaded;
  async function leaveRaw() { return !dirty() || await askConfirm('Discard changes?', 'Your edits to ' + view + ' are not saved.', 'Discard'); }
  async function fetchFiles() {
    const d = await getJSON('/api/config/files'); if (!d || !d.files) return false;
    files = {}; d.files.forEach(f => files[f.name] = f);
    document.querySelector('#md-tabs .tab[data-view="config.local.yaml"]').hidden = !files['config.local.yaml'];
    return true;
  }
  function goLine(line, col) {
    const ls = ta.value.split('\n'); let pos = 0; for (let i = 0; i < Math.min(line - 1, ls.length); i++) pos += ls[i].length + 1;
    pos += Math.max(0, (col || 1) - 1); ta.focus(); ta.setSelectionRange(pos, pos);
    ta.scrollTop = Math.max(0, (line - 3) * parseFloat(getComputedStyle(ta).lineHeight));
  }
  async function show(v, force) {
    if (v === view && !force) return;
    if (!force && !(await leaveRaw())) return;
    view = v;
    document.querySelectorAll('#md-tabs .tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.view === v)));
    if (!(await fetchFiles()) || !files[v]) { ta.value = loaded = ''; gutter(); say('could not read ' + v, 'bad'); return; }
    const f = files[v]; $('cfg-path').textContent = f.path + ' · keys are shown as «hidden» and kept when you save';
    ta.value = loaded = f.text; ta.scrollTop = 0; gutter(); say('');
  }
  document.querySelectorAll('#md-tabs .tab').forEach(t => t.onclick = () => show(t.dataset.view));
  async function check(save) {
    const f = files[view]; if (!f) return;
    say(save ? 'saving…' : 'checking…');
    const sent = ta.value;
    const r = await fetch('/api/config/' + (save ? 'save' : 'validate'), { method: 'POST', headers: hdr(), body: JSON.stringify({ name: view, text: sent, base: f.base }) }).catch(() => null);
    const d = r ? await r.json().catch(() => ({})) : {};
    if (!r || !r.ok) { say((d.errors && d.errors.length > 1 ? d.errors.map(x => '• ' + x).join('\n') : d.error) || 'offline: not checked', 'bad'); if (d.line) goLine(d.line, d.column); return; }
    if (!save) return say('Valid: the YAML parses and every model has a known provider.', 'ok');
    await fetchFiles(); if (view !== f.name) return;   // R693: closed or switched to the other file meanwhile
    loaded = files[view].text; if (ta.value === sent) ta.value = loaded; gutter();   // R669: typed while saving is kept
    say('Saved' + (d.backup ? ' (backup: ' + d.backup + ')' : ' (no change)') + '. Models reloaded.' + (d.restart ? ' runtime: changes apply after a restart.' : ''), 'ok');
    refreshModel();
  }
  $('cfg-check').onclick = () => check(false);
  $('cfg-save').onclick = () => check(true);
  $('cfg-revert').onclick = async () => { if (ta.value !== loaded && !await askConfirm('Revert?', 'Load ' + view + ' from disk again and drop your edits.', 'Revert')) return; await fetchFiles(); ta.value = loaded = (files[view] || {}).text || ''; gutter(); say(''); };
  const close = async () => { if (await leaveRaw()) { view = ''; dlg.close(); } };
  $('md-close').onclick = close;
  dlg.addEventListener('cancel', e => { if (dirty()) { e.preventDefault(); close(); } else view = ''; });   // Esc asks first when the file was edited
  openModels = async () => { await show('config.yaml', true); if (!dlg.open) dlg.showModal(); ta.focus(); ta.setSelectionRange(0, 0); };
})();
// R628: every command in one window. Each page adds one history step, so "<", Esc and the phone's Back all go one page back.
if (G('cmd-btn')) (function () {
  const dlg = $('more'), body = $('more-body'), msg = $('more-msg');
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  let box = body, seq = 0, stack = [], rowSeen = [], onEmpty = null, closing = null, goTo = '';
  const say = t => { msg.textContent = t || ''; msg.hidden = !t; };
  async function req(path, data) {   // errors show in the window: the chat behind it is covered
    try {
      const r = await fetch(path, data === undefined ? { headers: hdr() } : { method: 'POST', headers: hdr(), body: JSON.stringify(data) }), d = await r.json().catch(() => ({}));
      if (r.ok) { say(''); return d; }
      say(plainError(r, d));
    } catch (e) { say('No connection: nothing was changed.'); }
    return null;
  }
  const svg = d => {
    const ns = 'http://www.w3.org/2000/svg', g = document.createElementNS(ns, 'svg'), q = document.createElementNS(ns, 'path');
    for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', width: 20, height: 20, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) g.setAttribute(k, v);
    q.setAttribute('d', d); g.append(q); return g;
  };
  const ICON = { ask: 'M5 5h14v10H11l-4 4v-4H5z', export: 'M12 4v11M8 11l4 4 4-4M5 19h14', clear: 'M5 5h14v14H5zM12 8.5v7M8.5 12h7', go: 'M9 6l6 6-6 6',
    copy: 'M9 9h11v11H9zM5 15V4h11', compact: 'M4 9h16M4 15h16M12 2v4M10 4l2 2 2-2M12 22v-4M10 20l2-2 2 2', diff: 'M12 4v10M7 9h10M7 19h10', undo: 'M9 7L4 12l5 5M4 12h10a5 5 0 0 1 0 10', rewind: 'M4 12a8 8 0 1 0 3-6.2M4 4v5h5M12 8v4l3 2', load: 'M6 3h9l4 4v14H6zM9 13h6M12 10l3 3-3 3', note: 'M6 3h9l4 4v14H6zM9 11h7M9 15h7',
    usage: 'M5 20v-7M12 20V4M19 20v-10' };
  const head = title => { $('more-h').textContent = title; $('more-back').hidden = stack.length < 2 && !onEmpty; };
  function page(title) {   // drawn at once, filled when the server answers; returns "is it still the page shown?"
    const mine = ++seq; head(title); say(''); body.replaceChildren(); box = body; body.scrollTop = 0;
    if (!dlg.open) dlg.showModal();
    return () => mine === seq && dlg.open;
  }
  const wait = () => body.append(el('p', 'sec', 'Loading…'));
  const group = name => { const s = el('section'); box = el('div', 'mcard'); s.append(el('h4', 'cap', name), box); body.append(s); };
  const label = (name, desc) => { const s = el('span', 'grow', name); if (desc) s.append(el('small', '', desc)); return s; };
  const row = (name, desc, fn, icon, leads) => {
    const b = el('button', 'mrow'); b.type = 'button'; b.dataset.row = name; if (icon) b.append(svg(ICON[icon])); b.append(label(name, desc)); if (leads) b.append(svg(ICON.go));
    b.onclick = () => { if (leads) rowSeen[stack.length] = name + '|' + [...body.querySelectorAll('button.mrow')].indexOf(b); fn(b); }; box.append(b); return b;
  };
  const value = (k, v) => { const r = el('div', 'mrow'); r.append(el('span', 'grow', k), el('span', 'mval', v)); box.append(r); };
  const toggle = (name, desc, on, fn) => {
    const l = el('label', 'mrow'), c = el('input'); c.type = 'checkbox'; c.setAttribute('role', 'switch'); c.checked = on;
    c.onchange = async () => { c.disabled = true; if (!await fn(c.checked)) c.checked = !c.checked; c.disabled = false; c.focus(); };
    l.append(label(name, desc), c); box.append(l); return c;
  };
  const focusRow = () => {   // after "<": the row that was opened; on a new page: the first control
    const [name, i] = (rowSeen[stack.length] || '').split('|'), rows = [...body.querySelectorAll('button.mrow')];
    const f = (rows[i] && rows[i].dataset.row === name ? rows[i] : null) || body.querySelector('textarea, button:not(:disabled), input:not(:disabled)') || $('more-close');
    f.focus();
  };
  const diffView = text => { const p = el('pre', 'mdiff'); for (const l of (text || 'No differences.').split('\n')) p.append(el('span', /^(\+\+\+|---|diff |index |@@)/.test(l) ? 'dh' : l[0] === '+' ? 'da' : l[0] === '-' ? 'dd' : '', l + '\n')); body.append(p); };
  const nFiles = d => (d.match(/^diff --git /gm) || []).length;
  const files = n => n + (n === 1 ? ' file changes' : ' files change');

  function push(fn) { stack.push(fn); rowSeen.length = stack.length; history.pushState({ more: stack.length }, ''); fn(); }
  const back = () => { if (stack.length) history.back(); };
  function closeAll() {   // resolves once the history steps are gone, so what runs next writes the right address
    if (!stack.length) { if (dlg.open) dlg.close(); return Promise.resolve(); }
    onEmpty = null; const n = stack.length; stack = []; seq++; dlg.close();
    return new Promise(res => { const t = setTimeout(() => { closing = null; res(); }, 600); closing = () => { clearTimeout(t); closing = null; res(); }; history.go(-n); });
  }
  addEventListener('popstate', e => {
    if (closing) return closing();
    const to = (e.state && e.state.more) || 0; if (!stack.length || to >= stack.length) return;
    stack.length = to;
    if (to) return stack[to - 1]();
    seq++; dlg.close(); const f = onEmpty; onEmpty = null; if (f) f(); else $('cmd-btn').focus();
  });
  dlg.addEventListener('cancel', e => { e.preventDefault(); back(); });
  dlg.addEventListener('close', () => { if (stack.length) closeAll(); });
  $('more-close').onclick = () => { closeAll(); };
  $('more-back').onclick = back;
  dlg.addEventListener('keydown', e => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key) || /TEXTAREA|SELECT/.test(e.target.tagName)) return;
    const all = [...body.querySelectorAll('button.mrow:not(:disabled), .mrow input:not(:disabled), .mrow select')].filter(x => x.offsetParent); if (!all.length) return;
    const i = all.indexOf(document.activeElement); e.preventDefault();
    all[e.key === 'Home' ? 0 : e.key === 'End' ? all.length - 1 : e.key === 'ArrowDown' ? Math.min(all.length - 1, i + 1) : Math.max(0, i - 1)].focus();
  });
  const go = fn => async () => { await closeAll(); fn(); };

  async function menu() {
    const shown = page('Commands'); wait();
    const s = await req('/api/status'); if (!shown()) return;
    body.replaceChildren(); if (!s) { const b = el('button', 'btn', 'Try again'); b.type = 'button'; b.onclick = menu; body.append(b); return; }
    group('Chat');
    row('Ask on the side', 'Not kept in the chat', () => push(ask), 'ask', true);
    row('Copy chat', 'Your messages and the replies', copyChat, 'copy');
    row('Export', 'Download as a file', go(async () => { const st = await getJSON('/api/state'); if (st) exportChat(st.session_id); }), 'export');
    group('Context');
    let meter = contextMeter(s); box.append(meter);
    const c = row('Compact', ' ', async () => { if (await askCompact()) { await closeAll(); compactChat(true); } }, 'compact');   // asked over the window: Cancel returns to it
    const cl = row('Clear', ' ', async () => { if (await askConfirm('Clear this chat?', 'The next message starts fresh. This chat stays in the list.', 'Clear')) { await closeAll(); await post('/api/command', { name: 'clear' }); refreshModel(); } }, 'clear');   // R641, R650
    if (ctxFile) row('Load context', 'Puts “load context.md” in the message box', go(() => { const t = $('text'); t.value = 'load ' + ctxFile; t.focus(); t.dispatchEvent(new Event('input')); }), 'load');
    const at = el('div', 'mrow'), sel = el('select', 'sel');
    toggle('Auto-compact', 'When the chat is nearly full', s.auto_compact, async v => { const ok = await req('/api/option', { auto_compact: v }); if (ok) { at.hidden = !v; s.auto_compact = v; paint(); } return ok; });
    sel.setAttribute('aria-label', 'Compact when the chat is this full');
    for (const n of [...new Set([50, 60, 70, 80, 90, s.compact_pct])].sort((x, y) => x - y)) { const o = el('option', '', n + '%'); o.value = n; sel.append(o); }
    sel.value = s.compact_pct;
    sel.onchange = async () => { if (await req('/api/option', { compact_pct: Number(sel.value) })) { s.compact_pct = Number(sel.value); paint(); } else sel.value = s.compact_pct; };
    at.hidden = !s.auto_compact; at.append(label('Compact at'), sel); box.append(at);
    row('Usage and cost', 'Tokens, prices and budgets', go(openUsage), 'usage');   // R651
    group('Files');
    row('What changed', 'In the last turn', () => push(changes), 'diff', true);
    row('Undo last change', 'Shows it first', () => push(undo), 'undo', true);
    row('Rewind', 'Go back to an earlier point', () => push(rewind), 'rewind', true);
    group('Behaviour');
    toggle('Plan mode', 'Aurora plans; nothing is changed or run', !!(G('plan-on') || {}).checked, v => req('/api/plan', { on: v }));
    toggle('Fallback', 'Next model if one fails; may cost money', s.fallback, v => req('/api/option', { fallback: v }));
    let foot = statusFoot(s); body.append(foot);
    function paint() {   // R649: in place, so the focus and the scroll stay
      const m = contextMeter(s), f = statusFoot(s); meter.replaceWith(m); meter = m; foot.replaceWith(f); foot = f;
      c.disabled = s.busy || s.empty; c.querySelector('small').textContent = s.busy ? 'Wait for the reply to end' : s.empty ? 'Nothing to summarise yet' : 'Summarise the conversation';
      cl.disabled = s.busy; cl.querySelector('small').textContent = s.busy ? 'Wait for the reply to end' : 'Start fresh; this chat stays in the list';
    }
    paint();
    if (goTo) { const sec = c.closest('section'); goTo = ''; sec.scrollIntoView({ block: 'start' }); (sec.querySelector('button:not(:disabled), input') || $('more-close')).focus({ preventScroll: true }); }
    else focusRow();
    let last = JSON.stringify(s);
    let asking = false;   // R693: a slow link never piles the checks up
    const timer = setInterval(async () => {
      if (!shown()) return clearInterval(timer);
      if (document.hidden || asking) return;
      asking = true;
      try {
        const r = await fetch('/api/status', { headers: hdr() }); if (!r.ok) return;
        const n = await r.json(), j = JSON.stringify(n); if (!shown() || j === last) return;
        last = j; Object.assign(s, n); paint();
      } catch (e) {}   // offline: the page keeps what it showed
      finally { asking = false; }
    }, 2000);
  }
  function contextMeter(s) {   // R643: how full the context is, at the head of its section
    const pct = s.limit ? Math.round(100 * s.used / s.limit) : 0, m = el('div', 'mctx' + (pct >= 90 ? ' full' : pct >= 70 ? ' high' : ''));
    const top = el('div', 'mline'); top.append(el('strong', '', s.limit ? pct + '% used' : fmtTok(s.used) + ' tokens used'), el('span', 'mval', s.limit ? fmtTok(s.used) + ' of ' + fmtTok(s.limit) + ' tokens' : 'limit unknown'));
    m.append(top);
    if (s.limit) {
      const bar = el('div', 'mbar'), fill = el('i'); fill.style.width = Math.min(100, pct) + '%'; bar.setAttribute('aria-hidden', 'true'); bar.append(fill);
      if (s.auto_compact) { const at = el('b'); at.style.left = s.compact_pct + '%'; bar.append(at); }   // R649
      m.append(bar);
    }
    m.append(el('small', '', [s.auto_compact ? 'Compacts at ' + Math.round(s.compact_pct) + '%' : 'Auto-compact is off', s.compactions ? 'compacted ' + s.compactions + (s.compactions === 1 ? ' time' : ' times') : ''].filter(Boolean).join(' · ')));
    const p = s.parts;
    if (p && s.used) {   // R652
      const list = el('dl', 'mparts');
      for (const [k, v] of [['Instructions', p.system], ['Notes and files', p.attached], ['Conversation', p.chat], ['Tools and other', Math.max(0, s.used - p.system - p.attached - p.chat)]])
        if (v) list.append(el('dt', '', k), el('dd', '', '≈ ' + fmtTok(v)));
      m.append(list);
    }
    return m;
  }
  function statusFoot(s) {   // R644: what is answering, in two lines and a few tags
    const f = el('footer', 'mstat'), awake = !s.local || !!s.loaded;
    const who = el('div', 'mline'), dot = el('i', 'mdot' + (s.busy ? ' busy' : awake ? ' on' : ''));
    const name = el('strong', '', s.local && s.loaded ? s.loaded.split('/').pop() : s.model); name.title = name.textContent; who.append(dot, name); f.append(who);
    f.append(el('small', '', [s.provider === who.textContent ? '' : s.provider, s.busy ? 'replying' + (s.queued ? ', ' + s.queued + ' waiting' : '') : awake ? 'ready' : 'asleep, wakes when you send'].filter(Boolean).join(' · ')));
    const tags = el('div', 'mtags'); tags.append(el('span', s.sandbox ? '' : 'off', s.sandbox ? 'Sandbox on' : 'Sandbox off'));
    if (s.cost != null) tags.append(el('span', '', '$' + s.cost.toFixed(s.cost && s.cost < 1 ? 4 : 2) + ' this chat'));
    tags.append(el('span', '', 'v' + String(s.version).replace(/^v/, ''))); f.append(tags); return f;
  }
  // Ask: the question, the answer and the call itself outlive the page, so "<" and Close lose nothing
  const A = { draft: '', q: '', a: '', err: '', run: false, paint: null };
  async function sendAsk(q) {
    Object.assign(A, { q, a: '', err: '', run: true, draft: '' }); A.paint && A.paint();
    let asking = false;   // R685: a slow link never piles the checks up
    const poll = setInterval(async () => { if (asking) return; asking = true; try { const r = await fetch('/api/ask', { headers: hdr() }); const d = await r.json(); if (A.run && r.ok && d.text) { A.a = d.text; A.paint && A.paint(); } } catch (e) {} finally { asking = false; } }, 700);
    try { const r = await fetch('/api/ask', { method: 'POST', headers: hdr(), body: JSON.stringify({ text: q }) }), d = await r.json().catch(() => ({})); if (r.ok) A.a = d.answer; else A.err = plainError(r, d); }
    catch (e) { A.err = 'No connection: the answer did not arrive.'; }
    clearInterval(poll); A.run = false; if (A.err && !A.draft) A.draft = q; A.paint && A.paint();
  }
  function ask() {
    const shown = page('Ask on the side');
    const t = el('textarea'), b = el('button', 'btn primary'), q = el('p', 'askq'), out = el('div', 'ans msg md'), cp = el('button', 'btn'), err = el('p', 'bad');
    t.maxLength = 8000; t.placeholder = 'A quick question'; t.value = A.draft; t.setAttribute('aria-label', 'Your question'); t.setAttribute('enterkeyhint', 'send');
    b.type = cp.type = 'button'; cp.append(el('span', '', 'Copy')); out.setAttribute('role', 'status'); err.setAttribute('role', 'alert');
    const fire = () => { if (A.run) { req('/api/ask/stop', {}); return; } const x = t.value.trim(); if (x) { sendAsk(x); t.value = A.draft; } };
    t.oninput = () => { A.draft = t.value; };
    t.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !(matchMedia('(pointer:coarse)').matches && !matchMedia('(pointer:fine)').matches)) { e.preventDefault(); if (!A.run) fire(); } };
    b.onclick = fire; cp.onclick = () => copyFrom(cp, A.a);
    let drawn = null;
    A.paint = () => {
      if (!shown()) { A.paint = null; return; }
      b.textContent = A.run ? 'Stop' : 'Ask'; b.classList.toggle('primary', !A.run);
      q.textContent = A.q; q.hidden = !A.q; err.textContent = A.err; err.hidden = !A.err;
      const text = A.a || (A.run ? 'Thinking…' : ''); if (text !== drawn) { mdRender(out, text); drawn = text; }
      out.hidden = !text; cp.hidden = A.run || !A.a; if (!t.value && A.draft) t.value = A.draft;
    };
    body.append(t, b, q, err, out, cp, el('p', 'sec', 'The model sees this chat, but cannot use tools, and the answer is not added to it.')); A.paint(); t.focus();
  }
  async function changes() {
    const shown = page('What changed'); wait();
    const d = await req('/api/diff'); if (!shown()) return; body.replaceChildren(); if (!d) return;
    if (d.diff) { body.append(el('p', 'sec', files(nFiles(d.diff)) + ' in the last turn.')); diffView(d.diff + (d.cut ? '\n[… diff cut]' : '')); } else body.append(el('p', 'sec', d.note));
    $('more-back').focus();
  }
  function act(name, path, data, done) {   // the red button at the bottom of Undo and Rewind
    const r = el('div', 'btns two'), no = el('button', 'btn', 'Cancel'), yes = el('button', 'btn danger', name); no.type = yes.type = 'button'; no.onclick = back;
    yes.onclick = async () => { yes.disabled = no.disabled = true; const ok = await req(path, data); if (ok) { await closeAll(); if (done) note(done); } else yes.disabled = no.disabled = false; };
    r.append(no, yes); body.append(r); no.focus(); return yes;
  }
  async function undo() {
    const shown = page('Undo last change'); wait();
    const [p, s] = [await req('/api/undo'), await req('/api/status')]; if (!shown()) return; body.replaceChildren(); if (!p || !s) return;
    if (p.kind === 'none' || p.kind === 'error') { body.append(el('p', 'sec', p.kind === 'none' ? 'Nothing to undo: no checkpoint for this folder yet.' : (p.paths[0] || 'It cannot be undone.'))); return; }
    body.append(el('p', 'sec', s.busy ? 'A reply is running: stop it, or wait for it to end.' : 'Takes back the last change to ' + (p.kind === 'file' || p.paths.length === 1 ? p.paths[0] : p.paths.length + ' files') + '.'));
    diffView(p.diff || p.paths.join('\n')); act('Undo', '/api/undo', {}).disabled = s.busy;
  }
  async function rewind() {
    const shown = page('Rewind'); wait();
    const d = await req('/api/rewind'); if (!shown()) return; body.replaceChildren(); if (!d) return;
    if (!d.checkpoints.length) { body.append(el('p', 'sec', 'No earlier points yet: one is kept before every approved change or command.')); return; }
    body.append(el('p', 'sec', (d.busy ? 'A reply is running: you can look, but not go back until it ends. ' : '') + 'Puts the files back as they were; the chat stays. You can come back to now.'));
    group('Back to just before…');
    for (const c of d.checkpoints) {
      const when = c.ts ? new Date(c.ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
      const b = row(c.label, [when, c.age].filter(Boolean).join(' · '), () => push(() => point(c)), '', true); b.classList.add('ckpt');
    }
    focusRow();
  }
  async function point(c) {
    const shown = page('Rewind to here?'); wait();
    const [p, s] = [await req('/api/rewind?id=' + encodeURIComponent(c.id)), await req('/api/status')]; if (!shown()) return; body.replaceChildren(); if (!p || !s) return;
    const n = nFiles(p.diff);
    body.append(el('p', '', 'Before: ' + c.label), el('p', 'sec', s.busy ? 'A reply is running: stop it, or wait for it to end.' : n ? files(n) + (p.cut ? ' or more' : '') + '. Everything below is taken back, and files made since are deleted.' : 'Nothing is different now.'));
    if (n) { diffView(p.diff + (p.cut ? '\n[… diff cut]' : '')); act('Rewind', '/api/rewind', { id: c.id }).disabled = s.busy; }
  }
  async function copyChat(b) {
    const text = fetch('/api/chat-text', { headers: hdr() }).then(async r => { const d = await r.json(); if (!r.ok) throw new Error(plainError(r, d)); return d.text; });
    text.catch(() => {});
    const s = b.querySelector('small');
    try {   // Safari only lets a tap write to the clipboard when the write starts inside it
      if (window.ClipboardItem) await navigator.clipboard.write([new ClipboardItem({ 'text/plain': text.then(t => { if (!t) throw new Error('empty'); return new Blob([t], { type: 'text/plain' }); }) })]);
      else { const t = await text; if (!t) throw new Error('empty'); await navigator.clipboard.writeText(t); }
      s.textContent = 'Copied';
    } catch (e) {
      const t = await text.catch(x => { say(x.message || 'No connection.'); return null; });
      if (t) push(() => { page('Copy this chat'); body.append(el('p', 'sec', 'Select the text and copy it.')); const p = el('textarea'); p.readOnly = true; p.value = t; p.className = 'tall'; body.append(p); p.select(); });
      else if (t === '') say('Nothing to copy yet.');
    }
  }
  // R629: read a skill before switching it on
  window.openSkill = (x, done) => { onEmpty = done; push(() => skill(x.id)); };
  async function skill(id) {
    const shown = page('Loading'); wait();
    const n = await req('/api/notes/' + encodeURIComponent(id)); const st = n && await req('/api/state'), l = n && await req('/api/notes'); if (!shown()) return; body.replaceChildren(); if (!n || !st || !l) return;
    const meta = (l.notes || []).find(v => v.id === id) || {};
    head(n.title || 'Untitled'); if (n.summary) body.append(el('p', '', n.summary)); group('About ' + fmtTok(meta.tokens || 0) + (meta.tokens === 1 ? ' token' : ' tokens'));
    const mine = (st.skills || []).find(v => v.id === id);
    toggle('On in this chat', mine && mine.sent ? 'Already in this chat' : 'Goes with your next message', !!mine, v => req('/api/skills', { id, on: v }));
    if (mine && mine.sent) body.querySelector('input').disabled = true;
    if (n.type === 'skills') toggle('On in new chats', '', !!meta.default, v => req('/api/skills', { id, default: v }));
    row('Open in Notes', 'To edit it', go(() => window.openNote(id)), 'note');
    const t = el('div', 'msg md skilltext'); mdRender(t, n.text || 'This note is empty.'); t.tabIndex = 0; t.setAttribute('aria-label', 'Its text'); body.append(t);
    body.querySelector('input').focus();
  }
  $('cmd-btn').onclick = () => { if (dlg.open) return; onEmpty = null; push(menu); };
  window.openContext = () => { if (dlg.open) return; onEmpty = () => $('ctx').focus(); goTo = 'Context'; push(menu); };
})();
// R421: download one chat as an HTML file; the dialog asks how much of it (brief or everything)
function exportChat(id) {
  const d = $('export'); if (!d) return;
  const x = chatRows.find(r => r.id === id), title = (x && x.first) || '';
  $('ex-no').onclick = () => d.close();
  $('ex-yes').onclick = () => { const level = (d.querySelector('input[name=ex-level]:checked') || {}).value || 'brief'; d.close(); downloadChat(id, level, title); };
  d.showModal();
}
async function downloadChat(id, level, title) {
  const r = await fetch('/api/sessions/' + encodeURIComponent(id) + '/export?level=' + level + '&title=' + encodeURIComponent(title || ''), { headers: hdr() }).catch(() => null);
  if (!r || !r.ok) { note('could not download the chat', true); return false; }
  const slug = (title || 'chat').replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 50) || 'chat';
  const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob());
  a.download = 'aurora-' + slug + (level === 'full' ? '-full' : '') + '.html'; document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  return true;
}
// R418 (F1): a read-only link to one chat, for anyone who can reach this server; Stop sharing revokes it
async function shareChat(id) {
  let d; try { const r = await fetch('/api/share', { method: 'POST', headers: hdr(), body: JSON.stringify({ id }) }); d = await r.json().catch(() => ({})); if (!r.ok || !d.path) return note(d.error || 'no link made (HTTP ' + r.status + ')', true); }
  catch (e) { return note('offline: no link made', true); }
  const url = location.origin + d.path;
  let copied = false; try { await navigator.clipboard.writeText(url); copied = true; } catch (e) {}
  const until = d.expires ? 'until ' + new Date(d.expires * 1000).toLocaleDateString('en', { day: 'numeric', month: 'short', year: 'numeric' }) : 'until you stop sharing';
  // R668: keeping the link is the main button; the text says what the link shows and for how long
  const keep = await askChoice('Share link', (copied ? 'Copied. ' : '') + 'Anyone who can open this server and has the link can read this chat as it is now, ' + until + ' (read only, it never runs anything). Share again to include later messages.', 'Done', 'Stop sharing', url);
  if (keep === false)
    if (await post('/api/share/delete', { token: d.token })) note('link revoked');
}
// R418 (F5): a temperature for this page only, sent with each message; off = the model's own setting
const TEMP_KEY = 'aurora_web_temperature';
function pageTemperature() { const v = (() => { try { return localStorage.getItem(TEMP_KEY); } catch (e) { return null; } })(); return v === null || v === '' ? null : Number(v); }
if (G('temp-on')) {
  const on = G('temp-on'), r = G('temp'), out = G('temp-val'), t = pageTemperature();
  const paint = () => { r.hidden = !on.checked; out.textContent = on.checked ? Number(r.value).toFixed(2) : ''; };
  on.checked = t !== null; if (t !== null) r.value = t; paint();
  on.onchange = () => { try { if (on.checked) localStorage.setItem(TEMP_KEY, r.value); else localStorage.removeItem(TEMP_KEY); } catch (e) {} paint(); };
  r.oninput = () => { try { localStorage.setItem(TEMP_KEY, r.value); } catch (e) {} paint(); };
}
