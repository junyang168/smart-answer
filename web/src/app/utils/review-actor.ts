/** Keep the review page and signed API proxy on the same current identity. */
export function reviewActor(
  sessionEmail: string | null | undefined,
  environment: string | undefined,
  developmentActor: string | undefined,
): string | undefined {
  return sessionEmail ??
    (environment === "development" ? developmentActor ?? "dev@localhost" : undefined);
}
