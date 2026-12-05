import Dexie from 'dexie'

let db: Dexie | undefined
function connection() {
  if (!db) {
    db = new Dexie('trade-dashboard-offline')
    // Keep both stores and their original out-of-line keys so existing offline queues migrate in place.
    db.version(1).stores({ workspace: '', cache: '' })
  }
  return db
}

export async function browserLocalDb<T>(name: 'workspace' | 'cache', key: string, fallback: () => T, update?: (value: T) => T) {
  const database = connection()
  const table = database.table<T, string>(name)
  return database.transaction(update ? 'rw' : 'r', table, async () => {
    const value = (await table.get(key)) ?? fallback()
    if (!update) return value
    const next = update(value)
    await table.put(next, key)
    return next
  })
}
