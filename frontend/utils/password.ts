// The shortest password the server accepts (backend/app/core/auth.py,
// MIN_PASSWORD_LENGTH). `auth.passwordTooShort` names the same number.
export const MIN_PASSWORD_LENGTH = 6

/** Whether the server refused a sign-up or reset because of the password itself. */
export function isPasswordRefused(error: any): boolean {
  const code = error?.data?.detail?.code
  return code === 'REGISTER_INVALID_PASSWORD' || code === 'RESET_PASSWORD_INVALID_PASSWORD'
}
