from pyrogram import filters
from database.firebase import FirebaseStore
from helpers.search import rank
store=FirebaseStore()
def register(app):
    @app.on_message(filters.text & ~filters.command(["start","help","request","myrequests","history","history_status","history_cancel","history_resume","history_logs"]))
    async def search(_, message):
        q=message.text.strip()
        if len(q)<2:return
        # A purpose-built lookup node rather than downloading all files.
        terms=[t for t in q.lower().split() if t]
        found={}
        for term in terms[:3]:
            rows=await store.get("search_index/"+term[:1]) or {}
            found.update(rows)
        results=rank(q,found)
        if not results:
            await message.reply_text("No match found. Try another spelling or a shorter title.");return
        lines=[f"{i}. {x.get('movie_title') or x.get('series_name') or x.get('original_filename')}" for i,x in enumerate(results,1)]
        await message.reply_text("Matches:\n"+"\n".join(lines))
