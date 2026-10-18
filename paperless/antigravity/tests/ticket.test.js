const test = require('node:test');
const assert = require('node:assert/strict');
const { formatTicket } = require('../src/ticket');

test('formats a valid ticket description', () => {
  const result = formatTicket('Rock Festival', '2026-11-20');
  assert.strictEqual(result, 'Ticket: Rock Festival | Date: 2026-11-20');
});

test('throws an error when event name is empty', () => {
  assert.throws(
    () => formatTicket('', '2026-11-20'),
    {
      name: 'Error',
      message: 'Event name cannot be empty',
    }
  );
});

