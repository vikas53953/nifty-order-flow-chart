import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

export function inspectMarketDataDiskBytes(dataDir: string): number {
  if (!existsSync(dataDir)) {
    return 0;
  }

  let totalBytes = 0;
  const stack: string[] = [dataDir];

  while (stack.length > 0) {
    const current = stack.pop()!;
    const entries = readdirSync(current, { withFileTypes: true });
    for (const entry of entries) {
      const fullPath = join(current, entry.name);
      if (entry.isDirectory()) {
        stack.push(fullPath);
      } else if (entry.isFile()) {
        totalBytes += statSync(fullPath).size;
      }
    }
  }

  return totalBytes;
}
