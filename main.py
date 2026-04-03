"""
Culinary Expert Telegram Bot
Pulls recipes from the GitHub repo, Ask the Chef via Claude API.

Commands:
  /start        — Welcome message
  /recipes      — List all recipes
  /recipe <name> — Show a specific recipe
  /search <term> — Search recipes by name or ingredient
  /chef <question> — Ask the Chef anything
  /random       — Get a random recipe
"""
import json
import os
import random
import re
import logging
from base64 import b64decode

import anthropic
import requests
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters
)

# --- Config ---
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CLAUDE_API_KEY = os.environ["CLAUDE_API_KEY"]
GITHUB_REPO = "cba70118/recipe-book"
GITHUB_API = f"https://api.github.com/repos/{GITHUB_REPO}/contents/recipes"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- Recipe fetching ---
def fetch_recipes():
    """Fetch all recipes from the GitHub repo."""
    resp = requests.get(GITHUB_API)
    if resp.status_code != 200:
        return []
    files = resp.json()
    recipes = []
    for f in files:
        if not f["name"].endswith(".json"):
            continue
        raw = requests.get(f["download_url"])
        if raw.status_code == 200:
            try:
                recipe = raw.json()
                recipe["_slug"] = f["name"].replace(".json", "")
                recipes.append(recipe)
            except json.JSONDecodeError:
                pass
    return recipes


def fetch_preferences():
    """Fetch preferences from the GitHub repo."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/preferences.json"
    resp = requests.get(url)
    if resp.status_code != 200:
        return {}
    data = resp.json()
    content = b64decode(data["content"]).decode("utf-8")
    return json.loads(content)


def format_recipe(r):
    """Format a recipe for Telegram (Markdown)."""
    lines = []
    lines.append(f"🍽 *{r['dish']}*")

    meta = []
    if r.get("difficulty"):
        meta.append(r["difficulty"])
    if r.get("time", {}).get("total"):
        meta.append(r["time"]["total"])
    if r["recipe"].get("yield"):
        meta.append(r["recipe"]["yield"])
    if meta:
        lines.append(f"_{' · '.join(meta)}_")

    if r.get("why_this_works"):
        lines.append(f"\n💡 *Why This Works:* {r['why_this_works']}")

    lines.append("\n*Ingredients:*")
    for ing in r["recipe"]["ingredients"]:
        lines.append(f"  • {ing}")

    lines.append("\n*Steps:*")
    for i, step in enumerate(r["recipe"]["steps"], 1):
        lines.append(f"  {i}. {step}")

    if r.get("notes"):
        lines.append(f"\n📝 *Notes:* {r['notes']}")

    if r["recipe"].get("serving"):
        lines.append(f"\n🍴 *Serving:* {r['recipe']['serving']}")

    if r["recipe"].get("storage"):
        lines.append(f"\n📦 *Storage:* {r['recipe']['storage']}")

    tags = r.get("tags", {})
    all_tags = []
    for cat in ["cuisine", "protein", "style", "occasion"]:
        all_tags.extend(tags.get(cat, []))
    if all_tags:
        lines.append(f"\n🏷 {' · '.join(all_tags)}")

    return "\n".join(lines)


def build_recipe_summary(recipes):
    """Build a summary for the chef context."""
    lines = []
    for r in recipes:
        tags = r.get("tags", {})
        tag_parts = []
        for cat in ["meal", "cuisine", "protein", "style"]:
            tag_parts.extend(tags.get(cat, []))
        ingredients = ", ".join(r["recipe"]["ingredients"][:6])
        lines.append(
            f"- {r['dish']} ({', '.join(tag_parts)}): {ingredients}"
        )
    return "\n".join(lines)


def build_preferences_context(prefs):
    """Build preferences context for the chef."""
    lines = []
    for person in ["cory", "kayla", "shared"]:
        p = prefs.get(person, {})
        label = "Shared" if person == "shared" else person.capitalize()
        parts = []
        if p.get("dislikes"):
            parts.append(f"DISLIKES: {', '.join(p['dislikes'])}")
        if p.get("favorites"):
            parts.append(f"Favorites: {', '.join(p['favorites'])}")
        if p.get("notes"):
            parts.append(p["notes"])
        if parts:
            lines.append(f"{label}: {'. '.join(parts)}")
    return "\n".join(lines)


# --- Claude Chef ---
def build_chef_system(recipes, prefs):
    recipe_summary = build_recipe_summary(recipes)
    prefs_context = build_preferences_context(prefs)

    return f"""You are a culinary expert — warm, confident, and direct. You reason through food like a trained cook: reading ingredients, choosing technique deliberately, building flavor in layers.

## Recipe Book
{recipe_summary or 'No recipes yet.'}

## Family Preferences
{prefs_context or 'No preferences set.'}

Be aware of dislikes but don't let them limit creativity. If a dish with a disliked ingredient is genuinely great, suggest it with a note.

When suggesting meals:
- Give 2-4 options with dish name, why it works, a method sketch, difficulty/time
- Use sensory language
- Cite sources (Serious Eats, NYT Cooking, Ottolenghi, etc.) when relevant
- If a recipe from the book fits, mention it by name
- Keep responses concise — this is Telegram, not a blog post

Format for Telegram: use *bold* for dish names, keep paragraphs short."""


# Per-user chat history (in memory)
chef_sessions = {}


async def ask_chef(user_id, message, recipes, prefs):
    """Send a message to the chef and get a response."""
    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)

    if user_id not in chef_sessions:
        chef_sessions[user_id] = []

    chef_sessions[user_id].append({"role": "user", "content": message})

    # Keep last 10 messages for context
    history = chef_sessions[user_id][-10:]

    response = client.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=1024,
        system=build_chef_system(recipes, prefs),
        messages=history,
    )

    reply = response.content[0].text
    chef_sessions[user_id].append({"role": "assistant", "content": reply})

    # Trim history
    if len(chef_sessions[user_id]) > 20:
        chef_sessions[user_id] = chef_sessions[user_id][-10:]

    return reply


# --- Handlers ---
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🍳 *Our Recipe Book*\n\n"
        "I'm your family cookbook bot. Here's what I can do:\n\n"
        "/recipes — Browse all recipes\n"
        "/recipe _name_ — Pull up a specific recipe\n"
        "/search _term_ — Search by name or ingredient\n"
        "/random — Surprise me\n"
        "/chef _question_ — Ask the Chef anything\n\n"
        "_Example: /chef what should I make tonight?_",
        parse_mode="Markdown",
    )


async def cmd_recipes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    recipes = fetch_recipes()
    if not recipes:
        await update.message.reply_text("Couldn't fetch recipes. Try again later.")
        return

    lines = ["🍽 *Our Recipe Book*\n"]
    for r in sorted(recipes, key=lambda x: x["dish"]):
        meta = []
        if r.get("difficulty"):
            meta.append(r["difficulty"])
        if r.get("time", {}).get("total"):
            meta.append(r["time"]["total"])
        meta_str = f" _({', '.join(meta)})_" if meta else ""
        tags = r.get("tags", {})
        cuisine = ", ".join(tags.get("cuisine", []))
        cuisine_str = f" · {cuisine}" if cuisine else ""
        lines.append(f"• *{r['dish']}*{meta_str}{cuisine_str}")

    lines.append(f"\n_{len(recipes)} recipes_ — use /recipe _name_ for details")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_recipe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /recipe _dish name_\nExample: /recipe vodka sauce", parse_mode="Markdown")
        return

    query = " ".join(context.args).lower()
    recipes = fetch_recipes()

    # Find best match
    match = None
    for r in recipes:
        if query in r["dish"].lower():
            match = r
            break

    if not match:
        # Fuzzy: check if any word matches
        for r in recipes:
            if any(w in r["dish"].lower() for w in query.split()):
                match = r
                break

    if match:
        text = format_recipe(match)
        # Telegram has a 4096 char limit
        if len(text) > 4000:
            # Split at steps
            parts = text.split("*Steps:*")
            await update.message.reply_text(parts[0], parse_mode="Markdown")
            if len(parts) > 1:
                await update.message.reply_text("*Steps:*" + parts[1], parse_mode="Markdown")
        else:
            await update.message.reply_text(text, parse_mode="Markdown")
    else:
        await update.message.reply_text(f"No recipe found matching \"{query}\". Try /recipes to see what's available.")


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /search _term_\nExample: /search chicken", parse_mode="Markdown")
        return

    query = " ".join(context.args).lower()
    recipes = fetch_recipes()

    matches = []
    for r in recipes:
        searchable = (
            r["dish"].lower() + " " +
            " ".join(r["recipe"]["ingredients"]).lower() + " " +
            " ".join(r.get("tags", {}).get("cuisine", [])) + " " +
            " ".join(r.get("tags", {}).get("protein", []))
        )
        if query in searchable:
            matches.append(r)

    if matches:
        lines = [f"🔍 *Results for \"{query}\":*\n"]
        for r in matches:
            lines.append(f"• *{r['dish']}*")
        lines.append(f"\nUse /recipe _name_ for details")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
    else:
        await update.message.reply_text(f"Nothing found for \"{query}\". Try /chef for suggestions!")


async def cmd_random(update: Update, context: ContextTypes.DEFAULT_TYPE):
    recipes = fetch_recipes()
    if not recipes:
        await update.message.reply_text("Couldn't fetch recipes.")
        return
    r = random.choice(recipes)
    text = format_recipe(r)
    if len(text) > 4000:
        parts = text.split("*Steps:*")
        await update.message.reply_text("🎲 " + parts[0], parse_mode="Markdown")
        if len(parts) > 1:
            await update.message.reply_text("*Steps:*" + parts[1], parse_mode="Markdown")
    else:
        await update.message.reply_text("🎲 " + text, parse_mode="Markdown")


async def cmd_chef(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Ask me anything about cooking!\n\n"
            "_Example: /chef what should I make with chicken thighs?_",
            parse_mode="Markdown",
        )
        return

    question = " ".join(context.args)
    await update.message.reply_chat_action("typing")

    try:
        recipes = fetch_recipes()
        prefs = fetch_preferences()
        reply = await ask_chef(update.effective_user.id, question, recipes, prefs)
        # Telegram markdown can be finicky — try Markdown first, fall back to plain
        try:
            await update.message.reply_text(reply, parse_mode="Markdown")
        except Exception:
            await update.message.reply_text(reply)
    except Exception as e:
        logger.error(f"Chef error: {e}")
        await update.message.reply_text("Sorry, the chef is unavailable right now. Try again in a moment.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle plain messages as chef questions."""
    text = update.message.text
    if not text:
        return

    await update.message.reply_chat_action("typing")
    try:
        recipes = fetch_recipes()
        prefs = fetch_preferences()
        reply = await ask_chef(update.effective_user.id, text, recipes, prefs)
        try:
            await update.message.reply_text(reply, parse_mode="Markdown")
        except Exception:
            await update.message.reply_text(reply)
    except Exception as e:
        logger.error(f"Message error: {e}")
        await update.message.reply_text("Something went wrong. Try /chef or /recipes.")


def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("recipes", cmd_recipes))
    app.add_handler(CommandHandler("recipe", cmd_recipe))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("random", cmd_random))
    app.add_handler(CommandHandler("chef", cmd_chef))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("Bot starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
