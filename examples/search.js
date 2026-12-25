#!/usr/bin/env node
// Call the Behyaab search API from Node.js 18+ (built-in fetch).
//
// Environment:
//   BEHYAAB_URL (default http://localhost:8000)
//   BEHYAAB_API_KEY
//   BEHYAAB_COLLECTION_ID
//
// Usage:
//   node examples/search.js "رگولاتور پنج ولت"

const baseUrl = (process.env.BEHYAAB_URL || "http://localhost:8000").replace(/\/$/, "");
const apiKey = process.env.BEHYAAB_API_KEY;
const collectionId = process.env.BEHYAAB_COLLECTION_ID;
const query = process.argv[2] || "رگولاتور پنج ولت";

async function main() {
  if (!apiKey || !collectionId) {
    console.error("Set BEHYAAB_API_KEY and BEHYAAB_COLLECTION_ID");
    process.exit(1);
  }
  const response = await fetch(`${baseUrl}/collections/${collectionId}/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
    body: JSON.stringify({ query, limit: 10, mode: "hybrid", filters: {} }),
  });
  const text = await response.text();
  if (!response.ok) {
    console.error(`HTTP ${response.status}: ${text}`);
    process.exit(1);
  }
  console.log(JSON.stringify(JSON.parse(text), null, 2));
}

main().catch((error) => {
  console.error(`Request failed: ${error.message}`);
  process.exit(1);
});
