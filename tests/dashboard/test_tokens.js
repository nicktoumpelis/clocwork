// tests/dashboard/test_tokens.js
'use strict';
const { load } = require('./harness');
const { check, section, done } = require('./check');

const { checkAbsent } = require('./tokens_absent');
const { charted, checkSources } = require('./tokens_sources');

const page = load();
const { RAW, byId, charts } = page;
const T = RAW.summary.tokens;
if (!T || !T.per_day || !T.per_day.length) {
  // CLOCWORK_DASH_WORKSPACE can point at a real workspace whose repository
  // was never worked on with Claude Code here; the page then owes it nothing
  // about tokens, and the checks further down have no subject.
  checkAbsent(page, check, section);
  done();
  return;
}
const en = new Intl.NumberFormat('en-US');
const enPct = new Intl.NumberFormat('en-US', { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });
const card = label => byId('tokenStats').children.find(x => x.children[0].textContent === label);
const cardValue = label => { const c = card(label); return c && c.children[1].textContent; };
const cardNote = label => { const c = card(label); return c && c.children[2] && c.children[2].textContent; };

section('token section present');
check(byId('tokenSection').hidden === false, 'token section is shown when the workspace has token data');
check(page.headers.some(h => h.getAttribute('data-sort') === 'tokens'), 'Tokens column present');

section('token cards');
check(byId('tokenStats').children.length === 7, 'seven token cards');
const compactWhole = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 0 });
const compact3 = new Intl.NumberFormat('en-US', { notation: 'compact', maximumSignificantDigits: 3 });
const lifetime = T.lifetime_total >= 1e9 ? compactWhole : compact3;
check(cardValue('Tokens (lifetime est. ceiling)') === lifetime.formatRange(T.lifetime_total, T.lifetime_total),
      'lifetime card is coarse, en-US compact: ' + cardValue('Tokens (lifetime est. ceiling)'));
check(cardValue('Measured').indexOf('B') > 0 || cardValue('Measured').indexOf('M') > 0, 'measured card is abbreviated');
check(cardValue('Cache Read') === enPct.format(T.cache_read_share), 'cache read share');
check(cardValue('Output per Line') === en.format(T.output_per_line), 'output per line');

section('clarifications and footprint');
check(/re-read|context/i.test(cardNote('Cache Read') || ''), 'cache read card explains itself: ' + cardNote('Cache Read'));
check(/line/i.test(cardNote('Output per Line') || ''), 'output per line card explains itself: ' + cardNote('Output per Line'));
check(/kWh|MWh/.test(cardValue('Electricity (est.)') || ''), 'electricity card carries a unit: ' + cardValue('Electricity (est.)'));
// ECMA-402 exposes no measurement system, so the page derives it from the
// region: en-US maximises to the US, which is on US customary units.
const lb = new Intl.NumberFormat('en-US', { style: 'unit', unit: 'pound', maximumSignificantDigits: 2 });
check(cardValue('CO\u2082e (est.)') === lb.formatRange(T.co2_kg * 2.20462262, T.co2_kg * 2.20462262), 'co2 card in pounds for a US-customary region: ' + cardValue('CO\u2082e (est.)'));
check((cardNote('Electricity (est.)') || '').length > 0 && (cardNote('CO\u2082e (est.)') || '').length > 0,
      'both footprint cards state their assumption');
// The footprint follows the token ceiling, so it must not be presented as measured.
check(/order[- ]of[- ]magnitude|rough/i.test(byId('tokenNote').textContent), 'note flags the footprint as order-of-magnitude');

section('api cost');
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumSignificantDigits: 2 });
const usdExact = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
check(typeof T.lifetime_cost_usd === 'number' && T.lifetime_cost_usd > 0, 'blob carries a lifetime cost');
check(cardValue('API Cost (est.)') === usd.formatRange(T.lifetime_cost_usd, T.lifetime_cost_usd), 'cost card: coarse dollars at list prices: ' + cardValue('API Cost (est.)'));
check((cardNote('API Cost (est.)') || '').indexOf(usdExact.format(T.cost_usd)) === 0 && /measured/.test(cardNote('API Cost (est.)') || ''), 'cost note leads with the measured window figure: ' + cardNote('API Cost (est.)'));
check(/list price/i.test(byId('tokenNote').textContent), 'note explains the cost basis');

section('text written from the data');
const note = byId('tokenNote').textContent;
const S = T.sources || [];
const subtitle = byId('tokenChartSource').textContent;
check(S.length > 0 && S.every(s => subtitle.indexOf(s.label) >= 0) && / \u00b7 earlier days estimated from lines changed$/.test(subtitle),
      'subtitle names the measured agents: ' + subtitle);
if (S.length === 1 && S[0].key === 'claude-code') {
  check(subtitle === 'measured from Claude Code transcripts \u00b7 earlier days estimated from lines changed', 'one Claude Code source keeps the original subtitle');
}
check(note.indexOf('Opus 5 with a 1M context') < 0, 'the note assumes no particular repository\u2019s model');
check(S.filter(s => s.top_model).every(s => note.indexOf('mostly ' + s.top_model) > 0), 'the note names each agent\u2019s main model');
if (S.some(s => s.key === 'claude-code')) check(note.indexOf('about ' + en.format(30) + ' days') > 0, 'the note gives Claude Code\u2019s retention window');
if (T.unmeasured_agent_commits) {
  check(note.indexOf(en.format(T.unmeasured_agent_commits) + ' AI-attributed commit') >= 0 && T.unmeasured_agents.every(a => note.indexOf(a) >= 0),
        'the note counts and names the agents whose commits get no share and no estimate');
  check(note.indexOf(' no share of a day and no estimate: no token logs from their agent cover their work') > 0 && note.indexOf('no token figure') < 0,
        'and says what they lack without claiming that no tie gave any of them a figure');
} else {
  check(note.indexOf('no share of a day and no estimate') < 0, 'no unmeasured sentence when every agent has a rate');
}
check(/prompt length/.test(note), 'the note says prices tiered by prompt length are taken at their base rate');

section('token chart');
const token = charts[charts.length - 1];
check(charts.length === 6, 'token chart is the sixth chart');
if (charted(T).length > 1) {
  checkSources(page, check, section);
} else {
  const estimated = token.data.datasets[0];
  const measured = token.data.datasets[1];
  check(token.data.datasets.length === 2 && estimated.label === 'Estimated' && measured.label === 'Measured', 'two labelled datasets');
  check(estimated.data.length === T.per_day.filter(r => r[2] === 'e').length, 'estimated points match the e rows');
  check(measured.data.length === T.per_day.filter(r => r[2] === 'm').length, 'measured points match the m rows');
  check(measured.data.every(p => typeof p.x === 'string' && typeof p.y === 'number'), 'measured points are {x,y}');
  // The accent: Solarized blue #268bd2 taken half way to base03 #002b36 in
  // the light theme, (0.5 * (38, 139, 210) + 0.5 * (0, 43, 54)) = (19, 91, 132).
  check(measured.backgroundColor === 'rgba(19,91,132,0.6)' && token.options.scales.y.stacked !== true, 'one source keeps the unstacked blue bars');
  check(token.options.interaction.mode === 'nearest' && token.options.interaction.axis === 'x' && token.options.interaction.intersect === false,
        'the tooltip shows the date nearest the pointer, not a position or only a bar under it');
}

section('what a commit’s tokens are made of');
// A commit's tokens are the ones its own session is tied to (c[11]) and its
// share of the rest of its agent's day; c[12] is what they cost. Both are
// zero in output written before they were kept. A real workspace
// (CLOCWORK_DASH_WORKSPACE) holds whichever commits it holds, so each check
// runs over the shown commits of the kind it is about, if there are any, and
// the fixture alone is required to have some.
const fixture = !process.env.CLOCWORK_DASH_WORKSPACE;
const byHash = {};
RAW.commits.forEach(c => { byHash[c[1]] = c; });
const dayKind = {};
T.per_day.forEach(([d, , k]) => { dayKind[d] = k; });
const shownRows = p => p.byId('allCommitsBody').children.filter(r => r.className.indexOf('detail-row') < 0);
const titleOf = r => r.children[8].title;
const commitOf = r => byHash[page.cells(r)[1]];
const day = c => 'a' + ((c[9] || dayKind[c[2]]) === 'e' ? 'n estimated' : ' measured') + ' UTC day of its agent’s usage';
const usdCommit = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumSignificantDigits: 2 });
const costPart = c => c[12] > 0 ? ' · ' + usdCommit.format(c[12]) + ' at list prices' : '';
const shown = shownRows(page);
const untiedRows = shown.filter(r => commitOf(r)[8] > 0 && !(commitOf(r)[11] > 0));
if (fixture) check(untiedRows.length > 0, 'sanity: shown commits with tokens and none tied (' + untiedRows.length + ')');
check(untiedRows.every(r => { const c = commitOf(r);
        return titleOf(r) === en.format(c[8]) + ' tokens attributed from ' + day(c) + costPart(c); }),
      'an untied commit keeps its wording and gains its cost: ' + (untiedRows[0] && titleOf(untiedRows[0])));
if (fixture) check(untiedRows.some(r => commitOf(r)[9] === 'e') && untiedRows.some(r => commitOf(r)[9] === 'm'), 'sanity: both kinds of day among them');
check(untiedRows.every(r => !/tied/.test(titleOf(r))), 'no untied commit’s title mentions tied tokens');

const tiedRows = shown.filter(r => commitOf(r)[11] > 0 && commitOf(r)[8] > commitOf(r)[11]);
if (fixture) check(tiedRows.length > 0 && RAW.commits.some(c => c[12] > 0), 'sanity: shown commits with some of their tokens tied, and a cost (' + tiedRows.length + ')');
if (tiedRows.length) {
  const first = commitOf(tiedRows[0]);
  check(titleOf(tiedRows[0]) === en.format(first[8]) + ' tokens: ' + en.format(first[11]) + ' tied to its own session and ' +
        en.format(first[8] - first[11]) + ' by lines changed, its share of its agent’s day or an estimate where that day was not measured' + costPart(first),
        'a tied commit’s title names its tied tokens, the rest by lines changed and its cost: ' + titleOf(tiedRows[0]));
}
// A tied commit counts as measured even when its day was not, so its title must not call the rest a share of a measured day.
check(tiedRows.every(r => { const c = commitOf(r), t = titleOf(r);
        return t.indexOf(en.format(c[11]) + ' tied to its own session') > 0 && t.indexOf(en.format(c[8] - c[11]) + ' by lines changed, its share of its agent’s day') > 0 &&
               !/UTC day/.test(t); }),
      'every tied commit’s title names both parts, and no kind of day');
// Tokens that are all tied have no share of a day to name.
const allTied = load({ raw: R => { R.commits.forEach(c => { if (c[11] > 0) c[11] = c[8]; }); } });
const allRows = shownRows(allTied).filter(r => allTied.RAW.commits.find(c => c[1] === allTied.cells(r)[1])[11] > 0);
if (fixture) check(allRows.length > 0, 'sanity: shown commits with tied tokens to make wholly tied (' + allRows.length + ')');
check(allRows.every(r => / tokens, all tied to its own session/.test(titleOf(r)) && !/ share /.test(titleOf(r))),
      'a commit whose tokens are all tied says so and names no share: ' + (allRows[0] && titleOf(allRows[0])));
// A commit often costs cents, which a whole-dollar format would call nothing.
const cents = load({ raw: R => { R.commits.forEach(c => { if (c[8]) c[12] = 0.37; }); } });
const centsRows = shownRows(cents).filter(r => r.children[8].title);
if (fixture) check(centsRows.length > 0, 'sanity: shown commits with a figure to give 37 cents (' + centsRows.length + ')');
check(centsRows.every(r => titleOf(r).indexOf(' · ' + usdCommit.format(0.37) + ' at list prices') > 0),
      'a commit that cost 37 cents says so: ' + (centsRows[0] && titleOf(centsRows[0])));
const free = load({ raw: R => { R.commits.forEach(c => { c[12] = 0; }); } });
const freeRows = shownRows(free).filter(r => r.children[8].title);
if (fixture) check(freeRows.length > 0, 'sanity: shown commits with a figure to take the cost from (' + freeRows.length + ')');
check(freeRows.every(r => !/\$|list price/.test(titleOf(r))), 'a commit with no cost says nothing of cost (' + freeRows.length + ' titles)');

section('the Tokens column header');
// The script sets the header's title from the method the output was written under.
const HEADER_3 = 'Tokens attributed to the commit: those tied to its own session, plus its share of the rest of its ' +
  'agent\'s day, split by lines changed among the commits that credit each model, or among all of them when none does. ' +
  'For a day nobody measured, an estimate from the lines changed.';
const HEADER_OLD = 'Tokens attributed to the commit: its agent\'s measured or estimated total for the UTC day the commit was ' +
  'made on, split across that agent\'s commits of that day by lines changed';
const headerOf = p => (p.headers.filter(h => h.getAttribute('data-sort') === 'tokens')[0] || {}).title;
check(headerOf(page) === (T.method >= 3 ? HEADER_3 : HEADER_OLD), 'the header says what this output’s tokens are: ' + headerOf(page));
for (const [name, edit, want] of [['method 2', R => { R.summary.tokens.method = 2; }, HEADER_OLD],
                                  ['no method', R => { delete R.summary.tokens.method; }, HEADER_OLD],
                                  ['method 4', R => { R.summary.tokens.method = 4; }, HEADER_3]]) {
  check(headerOf(load({ raw: edit })) === want, name + ': the header says ' + (want === HEADER_3 ? 'ties and the share by model' : 'the day’s total split by lines'));
}

section('independent of the selection');
const before = [cardValue('Tokens (lifetime est. ceiling)'), cardValue('Measured'), cardValue('Output per Line')];
const updatesBefore = token.updates;
page.run('SEL.set({ lang: "' + RAW.languages[0] + '", type: "comment" })');
const after = [cardValue('Tokens (lifetime est. ceiling)'), cardValue('Measured'), cardValue('Output per Line')];
check(before.join('|') === after.join('|'), 'token cards ignore the Language and Line type selection');
check(token.updates === updatesBefore, 'token chart does not re-render on selection change');

done();
