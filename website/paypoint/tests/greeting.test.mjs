import test from 'node:test';
import assert from 'node:assert/strict';
import {timeGreeting} from '../lib/greeting.js';
test('greetings follow Lagos boundaries regardless of the browser timezone',()=>{
 for(const [time,expected] of [['2026-12-18T22:59:00Z','Good evening'],['2026-12-18T23:00:00Z','Good morning'],['2026-12-19T10:59:00Z','Good morning'],['2026-12-19T11:00:00Z','Good afternoon'],['2026-12-19T15:59:00Z','Good afternoon'],['2026-12-19T16:00:00Z','Good evening']])assert.equal(timeGreeting(new Date(time)),expected);
});
