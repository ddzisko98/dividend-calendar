{
  "name": "dividend-calendar",
  "main": "worker.js",
  "compatibility_date": "2026-12-01",
  "workers_dev": true,
  "assets": {
    "directory": "./site",
    "binding": "ASSETS",
    "run_worker_first": true
  },
  "kv_namespaces": [
    { "binding": "DB", "id": "a96a4dc9cc034fad982c6d3e80ba6a61" }
  ],
  "placement": { "region": "aws:eu-central-1" }
}
