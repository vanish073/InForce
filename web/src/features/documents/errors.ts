import { ApiError } from "../../api/client";

export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "NETWORK_ERROR") return "The API is not reachable. Is `inforce serve` running?";
    return `${error.message} (${error.code})`;
  }
  return error instanceof Error ? error.message : "Unknown error";
}
