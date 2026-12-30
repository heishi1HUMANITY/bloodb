export interface BloodbOptions {
  binaryPath?: string;
  host?: string;
  httpPort?: number;
  mongoPort?: number;
  inMemory?: boolean;
  dataDir?: string;
  apiKey?: string;
  mongoMaxConns?: number;
  dbName?: string;
  startupTimeoutMs?: number;
  extraArgs?: string[];
}

export interface DownloadOptions {
  version?: string;
  platform?: string;
  baseUrl?: string;
  allowInsecure?: boolean;
  timeoutMs?: number;
  destPath?: string;
}

export declare class BloodbMemoryServer {
  private constructor();
  static create(options?: BloodbOptions): Promise<BloodbMemoryServer>;
  readonly uri: string;
  readonly mongoUri: string;
  readonly httpUrl: string;
  readonly host: string;
  readonly mongoPort: number;
  readonly httpPort: number;
  readonly pid: number | undefined;
  readonly storageMode: "memory" | "disk";
  readonly dataDir: string | undefined;
  getUri(dbName?: string): string;
  stop(timeoutMs?: number): Promise<void>;
}

export declare function start(options?: BloodbOptions): Promise<BloodbMemoryServer>;
export declare function resolveBinary(explicitPath?: string): string;
export declare function downloadBinary(options?: DownloadOptions): Promise<string>;

declare const _default: {
  start: typeof start;
  BloodbMemoryServer: typeof BloodbMemoryServer;
  resolveBinary: typeof resolveBinary;
  downloadBinary: typeof downloadBinary;
};
export default _default;
