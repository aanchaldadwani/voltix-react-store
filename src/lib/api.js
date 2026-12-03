// Talks to the Flask backend (backend/app.py).
// Set VITE_API_URL in a .env file, e.g.  VITE_API_URL=http://127.0.0.1:5000
// Without it the store runs in demo mode: everything is saved in the browser only.
export const API_URL = (import.meta.env.VITE_API_URL || '').replace(/\/+$/, '')
export const apiEnabled = API_URL !== ''

export async function api(path, { method = 'GET', body, token } = {}) {
  let res
  try {
    res = await fetch(`${API_URL}/api${path}`, {
      method,
      headers: {
        ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    })
  } catch {
    throw new ApiError('Cannot reach the server. Check your connection and try again.', 0)
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new ApiError(data.error || 'Something went wrong. Please try again.', res.status)
  return data
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.status = status
  }
}
