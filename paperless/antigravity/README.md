# Ticket Formatter

A lightweight CommonJS module that generates standardized ticket descriptions from event names and dates.

## Prerequisites and Installation

- **Node.js**: version 20.0.0 or higher
- **npm**: included with Node.js

The project has no external dependencies. Check the runtime version using:

```bash
node -v
```

## Usage

Import the `formatTicket` function into your Node.js application:

```javascript
const { formatTicket } = require('./src/ticket');

const ticket = formatTicket('Rock Festival', '2026-11-20');
console.log(ticket);
// Output: Ticket: Rock Festival | Date: 2026-11-20
```

You can also run a quick invocation from the command line:

```bash
node -e "const { formatTicket } = require('./src/ticket'); console.log(formatTicket('Rock Festival', '2026-11-20'));"
```

### Parameters and Validation

- `eventName` (`string`): Name of the event. Must be a non-empty string. Surrounding whitespace is trimmed.
- `date` (`string`): Event date formatted strictly as `YYYY-MM-DD` (year range `0001`–`9999`). Must be a valid calendar date supporting Gregorian leap years.

## Running Tests

Execute the automated test suite using Node's native test runner:

```bash
npm test
```

Or directly via Node.js:

```bash
node --test
```

