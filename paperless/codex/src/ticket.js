const { validateEventName, validateEventDate } = require("./validators");

function formatTicket(eventName, date) {
  const normalizedEventName = validateEventName(eventName);
  const validatedDate = validateEventDate(date);

  return `Ticket: ${normalizedEventName} | Date: ${validatedDate}`;
}

module.exports = { formatTicket };
