// tests/dashboard/test_tokens_absent.js
'use strict';
const { load } = require('./harness');
const { check, section, done } = require('./check');
const { checkAbsent } = require('./tokens_absent');

const page = load({ tokens: false });
check(page.RAW.summary.tokens.per_day.length === 0 && page.RAW.commits.every(c => !c[8]), 'the variant really carries no token data');
checkAbsent(page, check, section);

// A table of rows is built from by_model alone, so rows in a block with no
// token days must not bring the table back.
const stray = load({ tokens: false, raw: R => {
  R.summary.tokens.by_model = [{ source: 'claude-code', label: 'Opus 4.6', model: 'claude-opus-4-6', effort: 'high', tokens: 1000,
                                 effort_estimated: 0, estimated: 0, turns: 1, turn_tokens: 1000, cost_usd: 1.5 }];
} });
section('no token days, but a by_model row');
check(stray.RAW.summary.tokens.by_model.length === 1 && stray.RAW.summary.tokens.per_day.length === 0, 'sanity: the row is there and no day is');
check(!stray.byId('tokenSection').find(e => e.id === 'tokenModels' || e.tagName === 'table'), 'still no table');
done();
