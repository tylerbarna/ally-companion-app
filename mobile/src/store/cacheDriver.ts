interface KeyValueCacheDriver {
  getString(key: string): string | undefined;
  set(key: string, value: string): void;
  delete(key: string): void;
}

function createCacheDriver(): KeyValueCacheDriver {
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const mmkvPkg = require('react-native-mmkv') as {
      MMKV?: new (cfg: { id: string }) => KeyValueCacheDriver;
    };
    if (typeof mmkvPkg.MMKV === 'function') {
      return new mmkvPkg.MMKV({ id: 'ally-companion-offline-cache' });
    }
  } catch {
    // Fall back to in-memory map in Node/Jest or before native prebuild
  }
  const map = new Map<string, string>();
  return {
    getString: (k) => map.get(k),
    set: (k, v) => {
      map.set(k, v);
    },
    delete: (k) => {
      map.delete(k);
    },
  };
}

/** Small things that stay on this phone after a restart. Nothing secret goes in here. */
export const cacheDriver = createCacheDriver();
