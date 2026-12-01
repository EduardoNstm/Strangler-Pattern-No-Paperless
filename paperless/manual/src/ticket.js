const { validateEventName, validateEventDate } = require('./validators');

function formatTicket(eventName, date) {
  const name = validateEventName(eventName);
  const validDate = validateEventDate(date);

  return `Ticket: ${name} | Date: ${validDate}`;
}

module.exports = { formatTicket };
