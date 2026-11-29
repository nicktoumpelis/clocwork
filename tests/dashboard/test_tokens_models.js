// tests/dashboard/test_tokens_models.js
// The table of tokens by model and effort under the token chart, and the
// sentence about cost in the chart's note. Every figure the page shows is
// compared with a figure computed here, from summary.tokens.by_model, with
// this file's own Intl formatters: never with another cell, never with
// anything the page computed.
'use strict';
const { load } = require('./harness');
const { check, section, done } = require('./check');
const { checkAbsent } = require('./tokens_absent');

const DASH = '—';
const HEADING = 'Tokens by model and effort';
const COST_SENTENCE = /priced per model at list prices, cache writes by how long they live, and the days nobody measured per model/;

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

// `lead` is the number of cells before Model: 1 when an Agent column comes first.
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
  check(others.every(tr => texts(tr)[2].indexOf('~') < 0 && texts(tr)[5].indexOf('~') < 0 && texts(tr)[2] !== ''),
        'and none shows a tokens or cost figure as approximate');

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
  check(texts(total)[2] === en.compact.format(T.measured_total + T.estimated_total),
        'its tokens are measured_total plus estimated_total: ' + texts(total)[2]);
  check(texts(total)[3] === en.compact.format(sum), 'its of which est. is the sum of the rows’: ' + texts(total)[3]);
  check(texts(total)[4] === '', 'its per response is empty');
  check(texts(total)[5] === en.usd.format(T.lifetime_cost_usd), 'its cost is lifetime_cost_usd: ' + texts(total)[5]);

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
  check(texts(total)[2] === en.compact.format(M.measured_total + M.estimated_total), 'tokens: ' + texts(total)[2]);
  check(texts(total)[5] === en.usd.format(5555), 'cost: ' + texts(total)[5]);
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
  check(total[2] === de.compact.format(G.measured_total + G.estimated_total) && total[3] === de.compact.format(rows.reduce((n, r) => n + r.effort_estimated + r.estimated, 0))
        && total[5] === de.usd.format(G.lifetime_cost_usd), 'and so does the total: ' + total.join(' | '));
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
  const total = body.children[body.children.length - 1];
  check(texts(total)[0] === 'Total' && texts(total)[3] === en.compact.format(S.measured_total + S.estimated_total),
        'the total row’s tokens are measured_total plus estimated_total: ' + texts(total)[3]);
  check(texts(total)[6] === en.usd.format(S.lifetime_cost_usd), 'and its cost is lifetime_cost_usd');
  const gemini = find(rows, { source: 'gemini' })[0];
  check(texts(body.children[rows.indexOf(gemini)])[2] === DASH, 'a source that records no effort shows a dash');
}

section('the cost note');
{
  // Only a block made under method 3 was priced that way; a real workspace may hold an older one.
  if (!real) check(T.method >= 3, 'sanity: the fixture\u2019s block was made under method 3');
  check(COST_SENTENCE.test(page.byId('tokenNote').textContent) === (T.method >= 3), 'the note says how cost is priced, for a block priced that way');
  check(/subscription charges/.test(page.byId('tokenNote').textContent) && /prompt length/.test(page.byId('tokenNote').textContent),
        'and keeps what it said before');
  // Output written before the cost was priced this way must not claim it was.
  const old = load({ raw: R => { R.summary.tokens.method = 2; } });
  check(!COST_SENTENCE.test(old.byId('tokenNote').textContent), 'a block made under an earlier method does not claim it');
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
  check(withTokens.length > 0, 'sanity: shown commits carry a figure (' + withTokens.length + ')');
  check(shown.every(r => !/undefined|NaN|null/.test(r.children[8].textContent + (r.children[8].title || ''))), 'no token cell or title reads undefined or NaN');
  check(withTokens.every(r => !/\$|list price|tied/.test(r.children[8].title)), 'a title carries no cost and no tied tokens, which it was never given');
  check(withTokens.every(r => /tokens attributed from an? (measured|estimated) UTC day of its agent’s usage$/.test(r.children[8].title)), 'it keeps its earlier wording');
}

done();
