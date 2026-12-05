/**
 * The caller's token under `stateway dev`, which prints a link ending in `#token=...`.
 *
 * The token is kept in this module's memory and removed from the address bar. It is never
 * written to browser storage, so a reload needs the link again. Behind an identity-aware proxy
 * there is no token: the proxy authenticates the browser.
 */
let token: string | undefined;

/** The token in a URL fragment such as `#token=abc`, if it has one. */
export function tokenFromFragment(fragment: string): string | undefined {
  const value = new URLSearchParams(fragment.replace(/^#/, '')).get('token');
  return value === null || value === '' ? undefined : value;
}

export function sessionToken(): string | undefined {
  if (token === undefined && typeof window !== 'undefined') {
    token = tokenFromFragment(window.location.hash);
    if (token !== undefined) {
      const { pathname, search } = window.location;
      window.history.replaceState(window.history.state, '', pathname + search);
    }
  }
  return token;
}
