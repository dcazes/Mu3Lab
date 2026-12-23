/**
 * What this device remembers between visits, so Home draws at once from the last figures instead of
 * starting blank: the answers useApi keeps, written to the browser's own database (IndexedDB) for the
 * person signed in. Nothing is read back until the server has said who that is; another person's are
 * erased then, and signing out erases everything. Without IndexedDB (private browsing) nothing is kept.
 */

export interface Remembered {
  path: string;
  data: unknown;
  /** When the server gave it (milliseconds). */
  at: number;
}

const NAME = 'mu3lab-memory';
const STORE = 'answers';
const OWNER = 'mu3lab.memory.owner';
const KEEP_MS = 30 * 86_400_000;

// What Home and its widgets show. Settings pages, keys and pasted secrets are never written down.
const KEPT =
  /^\/api\/v1\/(snapshot|home\/(board|board\/data|thermostat|search|ask\/chats|widgets\/known)|calendar\/events|automations|machines\/[^/?]+\/system)(\?|$)/;

let owner = '';
let database: Promise<IDBDatabase | null> | null = null;

function open(): Promise<IDBDatabase | null> {
  database ??= new Promise((resolve) => {
    if (typeof indexedDB === 'undefined') return resolve(null);
    try {
      const request = indexedDB.open(NAME, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: 'path' });
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => resolve(null);
      request.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
  return database;
}

function storedOwner() {
  try {
    return localStorage.getItem(OWNER) ?? '';
  } catch {
    return '';
  }
}

/** Run one step on the store; resolves when it is done, or failed (the memory is only a convenience). */
async function run<T>(mode: IDBTransactionMode, step: (store: IDBObjectStore) => IDBRequest<T>): Promise<T | null> {
  const db = await open();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const transaction = db.transaction(STORE, mode);
      const request = step(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = transaction.onabort = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

/** Whether an earlier visit left something here, before asking the server whose it is. */
export const hasMemory = () => Boolean(storedOwner());

/** The person signed in: their remembered answers, or none (and anyone else's erased). */
export async function openMemory(person: string): Promise<Remembered[]> {
  if (storedOwner() !== person) await clearMemory();
  owner = person;
  try {
    localStorage.setItem(OWNER, person);
  } catch {
    owner = ''; // without the owner's name nothing may be kept
    return [];
  }
  const found = ((await run('readonly', (store) => store.getAll())) ?? []) as Remembered[];
  const old = found.filter((item) => Date.now() - item.at > KEEP_MS);
  for (const item of old) void run('readwrite', (store) => store.delete(item.path));
  return found.filter((item) => !old.includes(item));
}

/** Write one answer down, once it is known whose it is. */
export function keep(path: string, data: unknown, at: number) {
  if (owner && KEPT.test(path)) void run('readwrite', (store) => store.put({ path, data, at }));
}

/** Erase everything (signing out). */
export async function clearMemory() {
  owner = '';
  try {
    localStorage.removeItem(OWNER);
  } catch {
    /* nothing was kept */
  }
  await run('readwrite', (store) => store.clear());
}
