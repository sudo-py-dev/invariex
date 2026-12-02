// Check-then-act across an await: two callers both miss the cache and both fetch.
const cache = {};

async function getUser(id) {
  if (!cache[id]) {
    const user = await fetchUser(id);
    cache[id] = user;
  }
  return cache[id];
}
