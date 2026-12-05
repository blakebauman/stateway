/** Calls to the service's JSON routes, with the caller's token when the page holds one. */

export interface Reply {
  status: number;
  /** The parsed JSON body, or an empty object when there is none. */
  body: unknown;
}

export class Service {
  readonly #token: string | undefined;
  readonly #fetch: typeof fetch;

  constructor(options: { token?: string | undefined; fetch?: typeof fetch } = {}) {
    this.#token = options.token;
    this.#fetch = options.fetch ?? ((input, init) => fetch(input, init));
  }

  async #send(path: string, init: RequestInit, headers: Record<string, string>): Promise<Reply> {
    const response = await this.#fetch(path, {
      ...init,
      headers:
        this.#token === undefined
          ? headers
          : { ...headers, authorization: `Bearer ${this.#token}` },
    });
    const body: unknown = await response.json().catch(() => ({}));
    return { status: response.status, body };
  }

  get(path: string, signal?: AbortSignal): Promise<Reply> {
    return this.#send(path, signal === undefined ? {} : { signal }, {});
  }

  post(path: string, body: unknown, method: 'POST' | 'PUT' = 'POST'): Promise<Reply> {
    return this.#send(
      path,
      { method, body: JSON.stringify(body) },
      { 'content-type': 'application/json' },
    );
  }

  put(path: string, body: unknown): Promise<Reply> {
    return this.post(path, body, 'PUT');
  }
}

export function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : {};
}

/** The service's error code for a reply that is not a success. */
export function errorCode(reply: Reply): string {
  const { error } = record(reply.body);
  return typeof error === 'string' ? error : `http_${reply.status}`;
}

/** Why a page could not load, in words for the person looking at it. */
export function problem(reply: Reply, role: string): string {
  switch (reply.status) {
    case 401:
      return 'The service did not accept your identity. Open your link to the workbench again.';
    case 403:
      return `Your access does not include this page. It needs the ${role} role.`;
    case 404:
      return 'This is not turned on for this service.';
    default:
      return `The service answered ${errorCode(reply)}.`;
  }
}
