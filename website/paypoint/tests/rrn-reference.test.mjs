import test from 'node:test';
import assert from 'node:assert/strict';
import {referenceRule,normalizeSlipReference} from '../lib/slip-reference.js';
test('card references accept RRN and preserve leading zeros',()=>{
 const rule=referenceRule('pos'),pattern=new RegExp('^(?:'+rule.pattern+')$');
 for(const value of ['727472150534','631313012611','000472150534','7Z748C145928','7z748c145928'])assert.equal(pattern.test(value),true);
 for(const value of ['150538','0','72747215053','7274721505340','7Z748C14592-'])assert.equal(pattern.test(value),false);
 assert.match(rule.help,/RRN/);assert.equal(normalizeSlipReference('7274 7215 0534'),'727472150534');
});
