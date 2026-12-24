export function emitDebugLog(adapter, event, fields = {}) {
  if (process.env.HOA_DSV41F_DEBUG !== "1") return;
  console.error(`[dsv41f-enhance:debug] ${JSON.stringify({ source: "dsv41f-enhance", adapter, event, ...fields })}`);
}
