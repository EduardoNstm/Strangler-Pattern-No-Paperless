function validateEventName(value) {
  if (typeof value !== "string") {
    throw new TypeError("Event name must be a string");
  }

  const normalizedName = value.trim();
  if (normalizedName.length === 0) {
    throw new Error("Event name cannot be empty");
  }

  return normalizedName;
}

function validateEventDate(value) {
  if (typeof value !== "string") {
    throw new TypeError("Event date must be a string");
  }

  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    throw new Error("Event date must follow YYYY-MM-DD");
  }

  const [year, month, day] = value.split("-").map(Number);
  if (year < 1 || year > 9999) {
    throw new Error("Event date is invalid");
  }

  const leapYear = year % 400 === 0 || (year % 4 === 0 && year % 100 !== 0);
  const daysInMonth = [
    31,
    leapYear ? 29 : 28,
    31,
    30,
    31,
    30,
    31,
    31,
    30,
    31,
    30,
    31,
  ];

  if (month < 1 || month > 12 || day < 1 || day > daysInMonth[month - 1]) {
    throw new Error("Event date is invalid");
  }

  return value;
}

module.exports = { validateEventName, validateEventDate };
