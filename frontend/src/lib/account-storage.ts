export const SESSION_KEY = 'docmind.authSession';
export const LEGACY_ACCESS_KEY = 'access_token';
export const LEGACY_REFRESH_KEY = 'refresh_token';

export function clearStoredAccountCredentials() {
  try {
    localStorage.removeItem(SESSION_KEY);
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    localStorage.removeItem(LEGACY_REFRESH_KEY);
  } catch {
    // Restricted browser storage must not prevent showing the transition page.
  }
}
