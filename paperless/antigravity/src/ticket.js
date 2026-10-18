const { validateEventName, validateEventDate } = require('./validators');

/**
 * Generates a standardized ticket description from event name and date.
 *
 * @param {string} eventName
 * @param {string} date
 * @returns {string} Formatted ticket description
 */
function formatTicket(eventName, date) {
  const normalizedEventName = validateEventName(eventName);
  const validatedDate = validateEventDate(date);

  return `Ticket: ${normalizedEventName} | Date: ${validatedDate}`;
}

module.exports = {
  formatTicket,
};
