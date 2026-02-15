function trimTrailingSlashes(value: string): string {
  return value.replace(/\/+$/, "");
}

export function getApiBase(): string {
  const configured = import.meta.env.VITE_API_BASE_URL?.trim();
  if (!configured) {
    return "";
  }
  return trimTrailingSlashes(configured);
}

export function getWsUrl(): string {
  const configured = import.meta.env.VITE_WS_URL?.trim();
  if (configured) {
    return configured;
  }
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  return `${protocol}://${window.location.host}/ws`;
}
