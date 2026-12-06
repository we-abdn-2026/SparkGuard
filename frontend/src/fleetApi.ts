export type Station = {
  id: string;
  name: string;
  enabled: boolean;
  revision: number;
  status: string;
  error: string;
  observed_at: number | null;
  state: null | {
    running: boolean;
    frame_count: number;
    capture_error: string;
    alert: { active: boolean };
    line_control?: { state: string };
    model?: {
      name: string;
      connected: boolean;
      stale: boolean;
      checked_at: number | null;
      resources?: {
        platform?: string;
        architecture?: string;
        memory_available_bytes?: number | null;
      };
      resources_checked_at?: number | null;
    };
    vision_runtime?: { status: string };
  };
};

export async function control<T>(
  path: string,
  body?: unknown,
  method?: string,
): Promise<T> {
  const response = await fetch(`/api/${path}`, {
    method: method ?? (body !== undefined ? "POST" : "GET"),
    headers:
      body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok)
    throw new Error(
      typeof value.detail === "string"
        ? value.detail
        : "请求未通过检查，请核对输入",
    );
  return value as T;
}
