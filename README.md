# Knowledge Hub

### Documentazione di riferimento

- [Guida Operativa](docs/GUIDA_OPERATIVA.md): architettura, comandi quotidiani (`status`, `index`, `maintain`, `search`), procedure di test (`pytest` e `uvx ruff`) e variabili d'ambiente.
- [Guida all'automazione](guida_automazione_knowledge_hub.md): sincronizzazione (`kh-sync` / `sync_knowledge_hub.sh`) e job automatico `launchd` (`com.lorenzobesson.knowledgehub.daily`).

### Sintesi RAG con `--answer`

Il comando `search` genera una risposta sintetica tramite Ollama (`/api/generate`) in streaming verboso:

```zsh
".venv/bin/python3" semantic_search_notion.py search 'machine learning python' --topic 'AI & Machine Learning' --top-k 15 --max-answer-sources 10 --answer --answer-model qwen3.5:9b --think off
```

#### Opzioni principali per la risposta RAG

* `--think` (`off` | `low` | `medium` | `high` | `on`, env `OLLAMA_ANSWER_THINK`, default `off`): controlla il ragionamento interno e il limite `num_predict`.
* `--min-answer-kw` (float, env `OLLAMA_MIN_ANSWER_KW`, default `0.0`): soglia minima keyword per includere una fonte nella sintesi (con fallback se nessun risultato ha match).
* `--max-answer-sources` (int, env `OLLAMA_MAX_ANSWER_SOURCES`, default `10`): limita le fonti inviate al modello mantenendo gli indici originali `[1]..[N]`.
* `OLLAMA_ANSWER_TIMEOUT` (secondi, default `180.0`): timeout sullo stream di Ollama.
