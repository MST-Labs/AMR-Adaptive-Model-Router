# amr-dispatch

Part of AMR (Adaptive Model Router) on this PC. It sends each request of a Claude Code turn to the model that
AMR selects (if that request brings no response, it is retried once on the session's own model and
recorded as a fallback), then shows a line built from the model the API reports. All routing logic lives in the local
Python engine; if that engine fails, the session keeps its own model. Remove with `claude plugin uninstall amr-dispatch@amr-local`.
