"""Daily promise-tracker agent for PromiseTracker TW.

The agent collects official sources (government press releases), matches them
against tracked campaign promises, asks a free-tier Gemini model to judge
progress, and only applies changes that pass deterministic validation.
"""
