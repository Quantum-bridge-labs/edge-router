# Edge Router — Smart Compute Routing

Routes AI agent tasks to the cheapest viable backend.

## Backends

| Backend | Cost | Capabilities |
|---------|------|-------------|
| Local (Ollama) | Free | Inference |
| Cloud GPU (Vast.ai) | $0.01/call | Inference, Training |
| Quantum (Wukong 72Q) | $0.10/call | Quantum circuits |

## API

### Route (recommend a backend)
```bash
curl -X POST http://localhost:3825/api/v1/route \
  -H "Content-Type: application/json" \
  -d '{"task_type": "inference"}'
```

### Execute (route + run)
```bash
curl -X POST http://localhost:3825/api/v1/execute \
  -H "Content-Type: application/json" \
  -d '{"task_type": "inference", "payload": {"model": "llama3.2:1b", "prompt": "Explain edge computing"}}'
```

### Task Types
- `inference` → local first, cloud fallback
- `training` → cloud GPU only
- `quantum` → Wukong hardware
- `auto` → cheapest available

### Other Endpoints
- `GET /api/v1/backends` — list backends + status
- `GET /api/v1/health` — health check (pings all backends)
- `GET /api/v1/stats` — routing statistics
- `GET /api/v1/history` — recent routing decisions

## Run
```bash
python3 server.py  # http://127.0.0.1:3825
```

## License

MIT + Patent Notice — see LICENSE

Edge Router by Quantum Bridge Labs
