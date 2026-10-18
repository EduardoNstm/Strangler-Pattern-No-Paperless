const test = require("node:test");
const assert = require("node:assert/strict");
const { formatTicket } = require("../src/ticket");

test("formats a ticket and trims surrounding event name whitespace", () => {
  assert.equal(
    formatTicket("  Tech Conference  ", "2026-10-10"),
    "Ticket: Tech Conference | Date: 2026-10-10",
  );
});

test("rejects an impossible event date with the specified error", () => {
  assert.throws(
    () => formatTicket("Concert", "2026-02-30"),
    {
      name: "Error",
      message: "Event date is invalid",
    },
  );
});
