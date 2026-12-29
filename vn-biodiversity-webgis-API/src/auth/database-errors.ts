export function isUniqueViolation(error: unknown, depth = 0): boolean {
  if (!error || typeof error !== 'object' || depth > 6) return false;
  const value = error as Record<string, unknown>;
  if (
    [value.code, value.originalCode].some(
      (code) => code === '23505' || code === 'P2002',
    )
  )
    return true;
  return ['meta', 'cause', 'driverAdapterError'].some((key) =>
    isUniqueViolation(value[key], depth + 1),
  );
}
