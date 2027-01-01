// The watch form shows a daily schedule as a time and days. A schedule it can't
// show has to be recognized, or saving a new title would rewrite it.
//
//   cd frontend && node --test tests/unit/watchSchedule.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { dailySchedule } from '../../utils/watches.ts'

test('daily, weekday and chosen-day schedules fill the form', () => {
  assert.deepEqual(dailySchedule('5 8 * * *'), { time: '08:05', dayMode: '*', days: [1] })
  assert.deepEqual(dailySchedule('30 18 * * 1-5'), { time: '18:30', dayMode: '1-5', days: [1] })
  assert.deepEqual(dailySchedule('0 9 * * 0,3'), { time: '09:00', dayMode: 'set', days: [0, 3] })
})

test('any other schedule is left alone', () => {
  for (const cron of ['0 9 1 * *', '0 8 * * MON-FRI', '0 8 * * 2-4', '0 8 * 6 *', '0 */2 * * *']) {
    assert.equal(dailySchedule(cron), null, cron)
  }
})
