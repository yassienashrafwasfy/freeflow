export const errorMessage = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** What the person should read when logging in or registering fails: the problem and the way out. */
export function authMessage(e: unknown): string {
  const status = /^(\d{3}) /.exec(errorMessage(e))?.[1];
  switch (status) {
    case "401":
      return "Email or password is incorrect. Check both and try again.";
    case "409":
      return "An account with this email already exists. Log in instead.";
    case "422":
      return "Enter a valid email address and a password of 8–128 characters.";
    case undefined:
      return "Can’t reach the server. Check your connection and try again.";
    default:
      return "Something went wrong on our side. Try again in a moment.";
  }
}
