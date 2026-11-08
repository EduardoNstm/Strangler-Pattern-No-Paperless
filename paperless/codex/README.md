# Ticket Formatter

A small CommonJS module that validates an event name and calendar date, then formats them as a ticket description.

## Requirements

- Node.js 20 or later
- npm

The project has no external dependencies. From the project directory, run the formatter with:

```sh
node -e 'const { formatTicket } = require("./src/ticket"); console.log(formatTicket("Rock Festival", "2026-11-20"));'
```

This prints `Ticket: Rock Festival | Date: 2026-11-20`.

## Tests

Run the automated tests with:

```sh
npm test
```