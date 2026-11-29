# Yâmarché Backend (FastAPI)

API FastAPI pour Yâmarché. Elle reçoit le backend critique qui vivait dans le front (`api/` et les écritures Firestore sensibles).

## Démarrage

```powershell
uv sync
uv run uvicorn app.main:app --reload --port 8002
```

- Santé : `GET http://localhost:8002/health`
- Documentation : `http://localhost:8002/docs` (dev uniquement)

## Tests et qualité

```powershell
uv run ruff check app tests
uv run mypy app
uv run pytest
```

## Déploiement Vercel

- Entrée : `app/main.py`
- `vercel.json` configure une seule fonction FastAPI.
- Variables d'environnement : copier `.env.example` et renseigner les secrets côté Vercel.
- Production : `ENVIRONMENT=production`, `SEED_DEMO` non applicable (pas de base SQL).