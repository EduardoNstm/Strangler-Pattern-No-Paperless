
function validateEventName(value) {
  if (typeof value !== 'string') {
    throw new TypeError('Event name must be a string');
  }

  const name = value.trim();

  if (!name) {
    throw new Error('Event name cannot be empty');
  }

  return name;
}

function validateEventDate(value) {
  if (typeof value !== 'string') {
    throw new TypeError('Event date must be a string');
  }

  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    throw new Error('Event date must follow YYYY-MM-DD');
  }

  const [year, month, day] = value.split('-').map(Number);

  const leapYear =
    year % 4 === 0 &&
    (year % 100 !== 0 || year % 400 === 0);

  const daysPerMonth = [
    31, leapYear ? 29 : 28, 31, 30,
    31, 30, 31, 31, 30, 31, 30, 31
  ];

  if (
    year === 0 ||
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > daysPerMonth[month - 1]
  ) {
    throw new Error('Event date is invalid');
  }

  return value;
}

module.exports = { validateEventName, validateEventDate };
