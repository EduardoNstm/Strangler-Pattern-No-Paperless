/**
 * Checks whether a given year is a leap year according to the Gregorian calendar.
 *
 * @param {number} year
 * @returns {boolean}
 */
function isLeapYear(year) {
  if (year % 400 === 0) {
    return true;
  }
  if (year % 100 === 0) {
    return false;
  }
  return year % 4 === 0;
}

/**
 * Returns the maximum number of days for a given month and year.
 *
 * @param {number} year
 * @param {number} month
 * @returns {number}
 */
function getDaysInMonth(year, month) {
  switch (month) {
    case 1:
    case 3:
    case 5:
    case 7:
    case 8:
    case 10:
    case 12:
      return 31;
    case 4:
    case 6:
    case 9:
    case 11:
      return 30;
    case 2:
      return isLeapYear(year) ? 29 : 28;
    default:
      return 0;
  }
}

/**
 * Validates and normalizes an event name.
 *
 * @param {unknown} value
 * @returns {string} Normalized event name
 */
function validateEventName(value) {
  if (typeof value !== 'string') {
    throw new TypeError('Event name must be a string');
  }

  const trimmed = value.trim();
  if (trimmed.length === 0) {
    throw new Error('Event name cannot be empty');
  }

  return trimmed;
}

/**
 * Validates an event date in YYYY-MM-DD format.
 *
 * @param {unknown} value
 * @returns {string} Validated date string
 */
function validateEventDate(value) {
  if (typeof value !== 'string') {
    throw new TypeError('Event date must be a string');
  }

  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    throw new Error('Event date must follow YYYY-MM-DD');
  }

  const [yearStr, monthStr, dayStr] = value.split('-');
  const year = Number(yearStr);
  const month = Number(monthStr);
  const day = Number(dayStr);

  if (year < 1 || year > 9999) {
    throw new Error('Event date is invalid');
  }

  if (month < 1 || month > 12) {
    throw new Error('Event date is invalid');
  }

  const maxDays = getDaysInMonth(year, month);
  if (day < 1 || day > maxDays) {
    throw new Error('Event date is invalid');
  }

  return value;
}

module.exports = {
  validateEventName,
  validateEventDate,
};
