const test = require('node:test');
const assert = require('node:assert/strict');

const { formatTicket } = require('../src/ticket');

test('formats a valid ticket', () => {
  assert.equal(
    formatTicket('Music Festival', '2024-02-29'),
    'Ticket: Music Festival | Date: 2024-02-29'
  );
});

test('rejects an invalid date', () => {
  assert.throws(
    () => formatTicket('Music Festival', '2025-02-29'),
    {
      name: 'Error',
      message: 'Event date is invalid'
    }
  );
});
