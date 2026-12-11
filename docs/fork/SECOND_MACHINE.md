# Running background work on a second machine

The fork can run its background work (evals, instruction rewrites, research, the
queue implementer) on a different Ollama than your chat model. A typical setup is
a second PC with an 8–12 GB card running a 7–8B model. Nothing here picks a model
for you.

## 1. On the second machine (Windows)

1. Install Ollama and pull whatever model you want to use there.
2. Make Ollama listen on the network instead of only on localhost. In PowerShell:

   ```powershell
   setx OLLAMA_HOST 0.0.0.0:11434
   setx OLLAMA_CONTEXT_LENGTH 16384
   ```

   Then quit Ollama from the tray and start it again so it picks the variables up.
3. Allow port 11434 from your local network only. In an elevated PowerShell:

   ```powershell
   New-NetFirewallRule -DisplayName "Ollama (LAN only)" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress LocalSubnet -Action Allow
   ```

   `LocalSubnet` keeps it off the internet. Ollama has no authentication, so never
   forward this port on your router.
4. Note the machine's LAN address (`ipconfig`, the IPv4 address), e.g. `192.168.1.50`.

Check from the main machine:

```powershell
curl http://192.168.1.50:11434/v1/models
```

## 2. In Odysseus on the main machine

Self-Improve → Settings → Background model:

- Endpoint URL: `http://192.168.1.50:11434/v1`
- Model: the name exactly as `ollama list` shows it on the second machine.

Save, then press Test. The result is kept as the model's health and shown under
the setting ("Healthy: answered in 1.4s, 2 min ago" or "Unreachable…").

### Per job

Under the background model, each job can get its own model. Unset jobs use the
background model. A sensible split for a 4080 plus a smaller second card:

| Job | Where | Why |
|---|---|---|
| Research | second machine, small model | many short calls, quality matters less |
| Evals | second machine, small model | runs often; the judge only scores |
| Instruction rewrites | either | short prompts |
| Queue implementer | main machine, your largest coder model | it writes the code that gets tested and merged |

To keep the implementer on the 4080, give it `http://localhost:11434/v1` and your
main model.

## When the second machine is off

Background calls fall back to your normal models (the Background Tasks model,
then the default chat model), so a sleeping second machine slows background
work down but never blocks it. The scheduled tasks also wait until you have been
idle, so the fallback does not compete with your chat while you are using it.

The same settings can come from the environment instead of the UI:
`ODYSSEUS_BG_ENDPOINT` + `ODYSSEUS_BG_MODEL` (the UI wins). Per-job models are UI
only.
