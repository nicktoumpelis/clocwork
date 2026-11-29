// tests/dashboard/test_tokens_models.js
// The table of tokens by model and effort under the token chart, and the
// sentences about the estimate and the cost in the chart's note. Every
// figure the page shows is compared with a figure computed here, from
// summary.tokens.by_model, with this file's own Intl formatters: never with
// another cell, never with anything the page computed.
'use strict';
const { load } = require('./harness');
const { check, section, done } = require('./check');
const { checkAbsent } = require('./tokens_absent');

const DASH = '—';
const HEADING = 'Tokens by model and effort';
const COST_SENTENCE = /cache reads at their own rate and cache writes by how long they live, and each estimated commit model by model at the prices of its own day: it is what/;

const formats = locale => ({
  compact: new Intl.NumberFormat(locale, { notation: 'compact', maximumSignificantDigits: 3 }),
  usd: new Intl.NumberFormat(locale, { style: 'currency', currency: 'USD', maximumSignificantDigits: 2 }),
});
const approx = (f, n) => f.formatRange(n, n);

const isId = id => e => e.id === id;
const tableOf = page => page.byId('tokenSection').find(isId('tokenModels'));
const bodyOf = page => page.byId('tokenSection').find(isId('tokenModelsBody'));
const headingOf = page => page.byId('tokenSection').find(e => e.tagName === 'h2' && e.textContent === HEADING);
const texts = tr => tr.children.map(td => td.textContent);
const headers = table => table.find(e => e.tagName === 'thead').findAll(e => e.tagName === 'th');

// What a row's six cells should read, from its figures alone: Model, Effort,
// Tokens, of which est., Per response, Cost.
function expectedCells(r, f) {
  const total = r.tokens + r.estimated;
  const guessed = r.effort_estimated + r.estimated;
  const whole = guessed === total && total > 0;
  return {
    model: r.label,
    effort: r.effort === 'unrecorded' ? DASH : r.effort,
    tokens: whole ? approx(f.compact, total) : f.compact.format(total),
    est: guessed ? f.compact.format(guessed) : '',
    perResponse: r.turns ? f.compact.format(r.turn_tokens / r.turns) : '',
    cost: r.cost_usd ? (whole ? approx(f.usd, r.cost_usd) : f.usd.format(r.cost_usd)) : '',
  };
}

// The total row's figures: the block's own totals, approximate once any day was estimated, as on the hero card.
function expectedTotal(T, rows, f) {
  const all = T.measured_total + T.estimated_total;
  const guessed = rows.reduce((n, r) => n + r.effort_estimated + r.estimated, 0);
  const rough = T.estimated_total > 0;
  return {
    tokens: rough ? approx(f.compact, all) : f.compact.format(all),
    est: guessed ? f.compact.format(guessed) : '',
    cost: T.lifetime_cost_usd ? (rough ? approx(f.usd, T.lifetime_cost_usd) : f.usd.format(T.lifetime_cost_usd)) : '',
  };
}

// `lead` is the number of cells before Model: 1 when an Agent column comes first.
function checkTotal(name, tr, T, rows, f, lead) {
  const cells = texts(tr), want = expectedTotal(T, rows, f);
  check(cells[0] === 'Total' && cells.slice(1, lead + 2).every(c => c === ''), name + ': it says Total and nothing else before the figures');
  check(cells[lead + 2] === want.tokens, name + ': tokens are ' + want.tokens + ' (' + cells[lead + 2] + ')');
  check(cells[lead + 3] === want.est, name + ': of which est. is "' + want.est + '" (' + cells[lead + 3] + ')');
  check(cells[lead + 4] === '', name + ': per response is empty');
  check(cells[lead + 5] === want.cost, name + ': cost is "' + want.cost + '" (' + cells[lead + 5] + ')');
}

function checkRow(name, tr, r, f, lead) {
  const cells = texts(tr).slice(lead);
  const want = expectedCells(r, f);
  check(cells[0] === want.model, name + ': model is ' + want.model + ' (' + cells[0] + ')');
  check(cells[1] === want.effort, name + ': effort is ' + want.effort + ' (' + cells[1] + ')');
  check(cells[2] === want.tokens, name + ': tokens are ' + want.tokens + ' (' + cells[2] + ')');
  check(cells[3] === want.est, name + ': of which est. is "' + want.est + '" (' + cells[3] + ')');
  check(cells[4] === want.perResponse, name + ': per response is "' + want.perResponse + '" (' + cells[4] + ')');
  check(cells[5] === want.cost, name + ': cost is "' + want.cost + '" (' + cells[5] + ')');
}

const find = (rows, props) => rows.filter(r => Object.keys(props).every(k => r[k] === props[k]));

function model(page) {
  const T = page.RAW.summary.tokens;
  return { T, rows: T.by_model || [], table: tableOf(page), body: bodyOf(page), heading: headingOf(page) };
}

const page = load();
const { T } = model(page);
if (!T || !T.per_day || !T.per_day.length) {
  // CLOCWORK_DASH_WORKSPACE can point at a real workspace with no token data.
  checkAbsent(page, check, section);
  done();
  return;
}

const real = !!process.env.CLOCWORK_DASH_WORKSPACE;
const en = formats('en-US');

section('the table under the chart');
{
  const { rows, table, body, heading } = model(page);
  if (!rows.length) {
    // A real workspace written before the table existed: no table, no heading.
    check(!table && !body && !heading, 'a workspace with no by_model shows neither the table nor its heading');
  } else {
    check(!!table && table.tagName === 'table', 'the table exists inside the token section');
    check(!!body && body.tagName === 'tbody' && body.parentNode === table, 'its body is addressable and belongs to it');
    check(!!heading && heading.parentNode === table.parentNode, 'the heading is "' + HEADING + '", beside the table');
    check(!!heading.id && table.getAttribute('aria-labelledby') === heading.id, 'the heading names the table: aria-labelledby "' + table.getAttribute('aria-labelledby') + '", heading id "' + heading.id + '"');
    // An Agent column comes first when the rows hold more than one agent, as a real workspace's can.
    const lead = new Set(rows.map(r => r.source)).size > 1 ? 1 : 0;
    const th = headers(table);
    check(th.length === 6 + lead && th.every(h => h.getAttribute('scope') === 'col'), (6 + lead) + ' column headers, each scope="col"');
    const names = (lead ? ['Agent'] : []).concat(['Model', 'Effort', 'Tokens', 'of which est.', 'Per response', 'Cost']);
    check(texts({ children: th }).join('|') === names.join('|'), 'the columns: ' + texts({ children: th }).join(', '));
    check(body.children.length === rows.length + 1, 'one row per by_model entry plus the total (' + body.children.length + ' for ' + rows.length + ')');
    check(body.children.every(tr => tr.tagName === 'tr' && tr.children.length === 6 + lead && tr.children.every(td => td.tagName === 'td')),
          'every row is a tr of ' + (6 + lead) + ' td');
    check(body.children.slice(0, rows.length).every((tr, i) => texts(tr)[lead] === rows[i].label),
          'the rows keep the order the analysis gave them');
    check(body.children.every(tr => tr.children.map(td => td.className).join() === (lead ? 'text,' : '') + 'text,text,,,,'),
          'the name cells are marked as text and the four figure cells are not');
    check(!/undefined|NaN|null/.test(texts(table).join('') + body.children.map(tr => texts(tr).join('')).join('')),
          'no cell reads undefined, NaN or null');

    section('every row, against by_model');
    rows.forEach((r, i) => checkRow(r.label + ' ' + r.effort + ' (' + r.source + ')', body.children[i], r, en, lead));
    if (lead) {
      const label = key => ((T.sources || []).filter(s => s.key === key)[0] || { label: key }).label;
      check(rows.every((r, i) => texts(body.children[i])[0] === label(r.source)), 'each row names its agent by label');
    }
    section('the total row, against the summary');
    checkTotal('Total', body.children[body.children.length - 1], T, rows, en, lead);
  }
}

if (!real) {
  section('named rows');
  const { rows, body } = model(page);
  const fable = find(rows, { source: 'claude-code', model: 'claude-fable-5-1', effort: 'xhigh' });
  const opus = find(rows, { source: 'claude-code', model: 'claude-opus-4-6', effort: 'high' });
  check(fable.length === 1 && opus.length === 1, 'sanity: the fixture has the two rows by their properties');
  [fable[0], opus[0]].forEach(r => {
    const tr = body.children[rows.indexOf(r)];
    checkRow(r.label + ' ' + r.effort, tr, r, en, 0);
    check(tr.className.indexOf('estimated-row') < 0, r.label + ' ' + r.effort + ': not marked as estimated');
  });
  // One row has an effort filled in as well as days nobody measured, so "of which est." is compared as their sum.
  check(opus[0].effort_estimated > 0 && opus[0].estimated > 0 && fable[0].effort_estimated === 0 && fable[0].estimated > 0,
        'sanity: the rows differ in what makes them estimated');

  section('the wholly estimated row');
  const whole = find(rows, { model: 'claude-opus-4-1-20250805' });
  check(whole.length === 1 && whole[0].tokens === 0 && whole[0].estimated > 0, 'sanity: one model has only estimated tokens');
  const wholeRow = body.children[rows.indexOf(whole[0])];
  check(wholeRow.className.split(/\s+/).indexOf('estimated-row') >= 0, 'it carries the estimated-row class');
  check(texts(wholeRow)[2] === approx(en.compact, whole[0].estimated) && texts(wholeRow)[2] !== en.compact.format(whole[0].estimated),
        'its tokens are in the approximate form: ' + texts(wholeRow)[2]);
  check(texts(wholeRow)[5] === approx(en.usd, whole[0].cost_usd) && texts(wholeRow)[5] !== en.usd.format(whole[0].cost_usd),
        'its cost is in the approximate form: ' + texts(wholeRow)[5]);
  const others = body.children.filter(tr => tr !== wholeRow);
  check(others.every(tr => tr.className.indexOf('estimated-row') < 0), 'no other row, the total included, carries the class');
  check(others.slice(0, -1).every(tr => texts(tr)[2].indexOf('~') < 0 && texts(tr)[5].indexOf('~') < 0 && texts(tr)[2] !== ''),
        'and no other model row shows a tokens or cost figure as approximate');

  section('rows with no turns, and with no recorded effort');
  const noTurns = rows.filter(r => !r.turns);
  check(noTurns.length >= 2, 'sanity: some rows count no responses (' + noTurns.length + ')');
  check(noTurns.every(r => texts(body.children[rows.indexOf(r)])[4] === ''), 'their per response cell is empty');
  const unrecorded = find(rows, { model: 'claude-haiku-4-5-20251001', effort: 'unrecorded' });
  check(unrecorded.length === 1, 'sanity: the Haiku row has no recorded effort');
  check(texts(body.children[rows.indexOf(unrecorded[0])])[1] === DASH, 'an unrecorded effort shows as a dash');
  check(body.children.slice(0, rows.length).every((tr, i) => (texts(tr)[1] === DASH) === (rows[i].effort === 'unrecorded')),
        'and only an unrecorded effort does');

  section('the total row');
  const total = body.children[body.children.length - 1];
  const sum = rows.reduce((n, r) => n + r.effort_estimated + r.estimated, 0);
  check(total.className.split(/\s+/).indexOf('total-row') >= 0, 'it is marked as the total');
  check(texts(total)[0] === 'Total' && texts(total)[1] === '', 'it says Total');
  check(T.estimated_total > 0, 'sanity: the fixture has days nobody measured');
  check(texts(total)[2] === approx(en.compact, T.measured_total + T.estimated_total) && texts(total)[2].indexOf('~') === 0,
        'its tokens are measured_total plus estimated_total, approximate as the hero card is: ' + texts(total)[2]);
  check(texts(total)[3] === en.compact.format(sum), 'its of which est. is the sum of the rows\u2019: ' + texts(total)[3]);
  check(texts(total)[4] === '', 'its per response is empty');
  check(texts(total)[5] === approx(en.usd, T.lifetime_cost_usd) && texts(total)[5].indexOf('~') === 0,
        'its cost is lifetime_cost_usd, approximate: ' + texts(total)[5]);

  section('no agent column with one agent');
  check(new Set(rows.map(r => r.source)).size === 1, 'sanity: one agent');
  check(headers(model(page).table)[0].textContent === 'Model', 'the first column is Model');
}

section('the total comes from the summary, not from the rows');
if (!real) {
  // The rows are rounded one by one and may differ from the block's totals by a few tokens, so the total is
  // read from the totals. Here they differ by a lot.
  const moved = load({ raw: R => { R.summary.tokens.measured_total += 3e9; R.summary.tokens.lifetime_cost_usd = 5555; } });
  const { T: M, rows, body } = model(moved);
  const total = body.children[body.children.length - 1];
  check(rows.reduce((n, r) => n + r.tokens + r.estimated, 0) !== M.measured_total + M.estimated_total, 'sanity: the totals no longer match the rows');
  check(texts(total)[2] === approx(en.compact, M.measured_total + M.estimated_total), 'tokens: ' + texts(total)[2]);
  check(texts(total)[5] === approx(en.usd, 5555), 'cost: ' + texts(total)[5]);
}

section('the total is exact when every day was measured');
if (!real) {
  // With nothing estimated the totals are the measured ones, and a figure with nothing uncertain in it is not approximate.
  const exact = load({ raw: R => { R.summary.tokens.estimated_total = 0; } });
  const { T: X, rows, body } = model(exact);
  const total = texts(body.children[body.children.length - 1]);
  check(X.estimated_total === 0, 'sanity: no estimated tokens in the totals');
  check(total[2] === en.compact.format(X.measured_total) && total[2].indexOf('~') < 0, 'tokens: ' + total[2]);
  check(total[5] === en.usd.format(X.lifetime_cost_usd) && total[5].indexOf('~') < 0, 'cost: ' + total[5]);
  checkTotal('Total', body.children[body.children.length - 1], X, rows, en, 0);
}

section('locale');
if (!real) {
  // Every figure follows the viewer's region: a German viewer reads German numbers, the total row's included.
  const de = formats('de-DE');
  const german = load({ locale: 'de-DE' });
  const { T: G, rows, body } = model(german);
  const want = r => { const w = expectedCells(r, de); return [w.model, w.effort, w.tokens, w.est, w.perResponse, w.cost]; };
  check(body.children.slice(0, rows.length).every((tr, i) => texts(tr).join('|') === want(rows[i]).join('|')),
        'every row reads in German: ' + texts(body.children[0]).join(' | '));
  const total = texts(body.children[body.children.length - 1]);
  const wantTotal = expectedTotal(G, rows, de);
  check(total[2] === wantTotal.tokens && total[3] === wantTotal.est && total[5] === wantTotal.cost && wantTotal.tokens !== expectedTotal(G, rows, en).tokens,
        'and so does the total: ' + total.join(' | '));
  check(rows.some(r => r.cost_usd && de.usd.format(r.cost_usd) !== en.usd.format(r.cost_usd)), 'sanity: German and US figures differ');
}

section('several agents');
{
  const many = load({ variant: 'sources' });
  const { T: S, rows, table, body } = model(many);
  const label = key => S.sources.find(s => s.key === key).label;
  const th = headers(table);
  check(rows.length > 0 && new Set(rows.map(r => r.source)).size === 3, 'sanity: three agents in by_model');
  check(texts({ children: th }).join('|') === 'Agent|Model|Effort|Tokens|of which est.|Per response|Cost', 'an Agent column comes first: ' + texts({ children: th }).join(', '));
  check(th.every(h => h.getAttribute('scope') === 'col') && body.children.every(tr => tr.children.length === 7), 'seven columns throughout');
  check(body.children.slice(0, rows.length).every((tr, i) => texts(tr)[0] === label(rows[i].source)),
        'each row names its agent by label: ' + body.children.slice(0, rows.length).map(tr => texts(tr)[0]).filter((v, i, a) => a.indexOf(v) === i).join(', '));
  check(body.children.every(tr => tr.children.map(td => td.className).join() === 'text,text,text,,,,'), 'the three name cells are text');
  rows.forEach((r, i) => checkRow(label(r.source) + ' ' + r.label + ' ' + r.effort, body.children[i], r, en, 1));
  checkTotal('Total', body.children[body.children.length - 1], S, rows, en, 1);
  const gemini = find(rows, { source: 'gemini' })[0];
  check(texts(body.children[rows.indexOf(gemini)])[2] === DASH, 'a source that records no effort shows a dash');
}

section('an agent the sources do not list');
{
  // The Agent column names an agent by the label of its sources entry; one that has none shows its key.
  const lost = load({ variant: 'sources', raw: R => { R.summary.tokens.sources = R.summary.tokens.sources.filter(s => s.key !== 'codex'); } });
  const { T: L, rows, body } = model(lost);
  const label = key => (L.sources.filter(s => s.key === key)[0] || { label: key }).label;
  check(!L.sources.some(s => s.key === 'codex') && rows.some(r => r.source === 'codex'), 'sanity: codex rows remain, its sources entry does not');
  check(body.children.slice(0, rows.length).every((tr, i) => texts(tr)[0] === label(rows[i].source)), 'each row names its agent by label, or by key without one');
  const codex = body.children.filter((tr, i) => i < rows.length && rows[i].source === 'codex');
  check(codex.length > 0 && codex.every(tr => texts(tr)[0] === 'codex'), 'the rows of the agent with no entry read its key: ' + codex.map(tr => texts(tr)[0]).join(', '));
  check(body.children.filter((tr, i) => i < rows.length && rows[i].source === 'claude-code').every(tr => texts(tr)[0] === 'Claude Code'), 'and the others keep their labels');
}

section('the note says how the estimate and the cost were made');
{
  // Method 3 estimates each commit at its own agent's rate and prices it model by model; earlier output estimated
  // a source's commits at its one rate and scaled the measured cost. A real workspace may hold either.
  const int = new Intl.NumberFormat('en-US');
  const rated = (T.sources || []).filter(s => s.ratio);
  if (!real) check(T.method >= 3 && rated.length > 0, 'sanity: the fixture\u2019s block was made under method 3, with a rate (' + rated.length + ')');
  const perAgent = s => 'Its earlier days are estimated commit by commit, each at the tokens per line changed that the commits ' +
    'giving the same name in their trailer were given on its measured days, or, for a name given none there, at the rate of ' +
    'its model family, else at the rate across all its commits; a rate measured over few lines leans on the wider one. ' +
    'Every rate is scaled so that the rate across all its commits ' +
    'is its measured tokens over the lines they changed on its measured days: ' + int.format(Math.round(s.ratio)) + ' tokens per line changed. ';
  const oneRate = s => 'Its earlier days are estimated at ' + int.format(Math.round(s.ratio)) +
    ' tokens per line changed in commits credited to ' + s.label + ', calibrated only on its measured window';
  const OLD_COST = /cache reads and writes at their own rates, and scales with the same ceiling: it is what/;
  const kept = (name, note) => check(/subscription charges/.test(note) && /prompt length/.test(note) && /upper bound/.test(note),
                                     name + ': the rest of the note is as it was');
  function checkNew(name, note) {
    check(COST_SENTENCE.test(note) && !OLD_COST.test(note), name + ': the cost is priced model by model, and not scaled');
    check(rated.every(s => note.indexOf(perAgent(s)) >= 0), name + ': each source with a rate is estimated per agent, at its rate across them all');
    check(note.indexOf('estimated at ') < 0, name + ': no source is said to be estimated at one rate');
    kept(name, note);
  }
  function checkOld(name, note) {
    check(OLD_COST.test(note) && !COST_SENTENCE.test(note), name + ': the cost scales with the ceiling, and is not said to be priced per model');
    check(rated.every(s => note.indexOf(oneRate(s)) >= 0), name + ': each source with a rate is estimated at that one rate');
    check(note.indexOf('commit by commit') < 0 && note.indexOf('model family') < 0, name + ': no estimate is said to be per agent');
    kept(name, note);
  }
  (T.method >= 3 ? checkNew : checkOld)('this block, method ' + T.method, page.byId('tokenNote').textContent);
  // Output written under an earlier method, or before the method was written, keeps the wording true of it.
  checkOld('method 2', load({ raw: R => { R.summary.tokens.method = 2; } }).byId('tokenNote').textContent);
  checkOld('no method', load({ raw: R => { delete R.summary.tokens.method; } }).byId('tokenNote').textContent);
  checkNew('method 4', load({ raw: R => { R.summary.tokens.method = 4; } }).byId('tokenNote').textContent);
}

section('the note on a source without a rate');
{
  // A source whose agents changed no line on its measured days has no rate. Under method 3 the tokens tied to a
  // commit's own session still reach that commit, whatever its trailer says, and only Claude Code's records hold ties.
  const tiedText = s => 'No commit credited to ' + s.label + ' changed a line on its measured days, so only the tokens tied to a ' +
    'commit\u2019s own session reach a commit, and no earlier day is estimated for it. ';
  const noneText = s => 'No commit credited to ' + s.label + ' changed a line on its measured days, so its tokens land on no commit and ' +
    'no earlier day is estimated for it. ';
  const unrated = edit => load({ raw: R => { R.summary.tokens.sources.forEach(s => { s.ratio = 0; }); R.summary.tokens.ratio = 0; edit(R); } });
  const S = T.sources || [];
  const claude = S.filter(s => s.key === 'claude-code');
  if (!real) check(claude.length === 1 && T.tied_tokens > 0 && T.method >= 3, 'sanity: the fixture holds Claude Code with tied tokens, under method 3');
  if (S.length) {
    const tiedNote = unrated(() => {}).byId('tokenNote').textContent;
    check(T.tied_tokens > 0 ? claude.every(s => tiedNote.indexOf(tiedText(s)) >= 0 && tiedNote.indexOf(noneText(s)) < 0) : true,
          'with ties, Claude Code says only tied tokens reach a commit: ' + tiedNote.slice(0, 260));
    check(S.filter(s => s.key !== 'claude-code').every(s => tiedNote.indexOf(noneText(s)) >= 0),
          'and every other source, which holds no ties, keeps saying its tokens land on no commit');
    const noTies = unrated(R => { R.summary.tokens.tied_tokens = 0; R.summary.tokens.tied_commits = 0; }).byId('tokenNote').textContent;
    check(S.every(s => noTies.indexOf(noneText(s)) >= 0) && noTies.indexOf('tied to a commit') < 0,
          'without ties, every source says its tokens land on no commit');
    const older = unrated(R => { R.summary.tokens.method = 2; }).byId('tokenNote').textContent;
    check(S.every(s => older.indexOf(noneText(s)) >= 0) && older.indexOf('tied to a commit') < 0,
          'an output of method 2 keeps the wording true of it');
  }
}

section('without by_model');
for (const [name, edit] of [['missing', R => { delete R.summary.tokens.by_model; }],
                            ['empty', R => { R.summary.tokens.by_model = []; }]]) {
  let ran = true, bare;
  try { bare = load({ raw: edit }); } catch (e) { ran = false; console.log(e); }
  check(ran, 'the page runs with by_model ' + name);
  if (!ran) continue;
  check(bare.byId('tokenSection').hidden === false && bare.byId('tokenStats').children.length > 0, 'the token section is still shown with by_model ' + name);
  check(!tableOf(bare) && !bodyOf(bare), 'no table with by_model ' + name);
  check(!headingOf(bare) && !bare.byId('tokenSection').find(e => e.tagName === 'h2' && /by model/i.test(e.textContent)), 'no heading with by_model ' + name);
}

section('an output written before commits carried tied tokens and cost');
{
  const old = load({ raw: R => {
    delete R.summary.tokens.by_model; R.summary.tokens.method = 2;
    R.commits.forEach(c => { c.length = 11; });
  } });
  const shown = old.byId('allCommitsBody').children.filter(r => r.className.indexOf('detail-row') < 0);
  const withTokens = shown.filter(r => r.children[8].title);
  if (!real) check(withTokens.length > 0, 'sanity: shown commits carry a figure (' + withTokens.length + ')');
  check(shown.every(r => !/undefined|NaN|null/.test(r.children[8].textContent + (r.children[8].title || ''))), 'no token cell or title reads undefined or NaN');
  check(withTokens.every(r => !/\$|list price|tied/.test(r.children[8].title)), 'a title carries no cost and no tied tokens, which it was never given');
  check(withTokens.every(r => /tokens attributed from an? (measured|estimated) UTC day of its agent’s usage$/.test(r.children[8].title)), 'it keeps its earlier wording');
}

done();
