import os, sqlite3, subprocess, shutil, json, base64, html
from pathlib import Path
from datetime import date, datetime, timedelta
from fastapi import FastAPI, Request, Form, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from starlette.middleware.sessions import SessionMiddleware
from dotenv import load_dotenv
ROOT=Path(__file__).parent; load_dotenv(ROOT/'.env'); DATA=ROOT/'data'; UP=DATA/'uploads'; DB=DATA/'lesson_gate.db'; UP.mkdir(parents=True,exist_ok=True)
app=FastAPI(); app.add_middleware(SessionMiddleware,secret_key=os.getenv('SECRET_KEY','change-this'))
def db(): c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def setting(k,d=''):
 c=db(); r=c.execute('select value from settings where key=?',(k,)).fetchone(); c.close(); return r[0] if r else d
def missions():
 c=db(); r=[dict(x) for x in c.execute('select * from missions where day=? order by id',(str(date.today()),))]; c.close(); return r
def complete(): return all(x['status']=='complete' for x in missions())
def init():
 c=db(); c.execute('create table if not exists settings(key text primary key,value text)'); c.execute("create table if not exists missions(id integer primary key,day text,kind text,title text,status text default 'pending',score real default 0)"); c.execute("create table if not exists submissions(id integer primary key,mission_id integer,file_name text,status text default 'pending',feedback text default '',created_at text)"); c.execute('create table if not exists activity(id integer primary key,message text,created_at text)'); c.execute("create table if not exists ai_drafts(id integer primary key,subject text,topic text,content text,status text default 'draft',created_at text)")
 for k,v in {'child_name':os.getenv('CHILD_NAME','Buddy'),'typing_accuracy':'90','vm_minutes':os.getenv('VM_MINUTES','60')}.items(): c.execute('insert or ignore into settings values(?,?)',(k,v))
 if not c.execute('select count(*) from missions where day=?',(str(date.today()),)).fetchone()[0]:
  for k,t in [('math','Math Mission'),('typing','Typing Mission'),('spelling','Spelling Mission')]: c.execute('insert into missions(day,kind,title) values(?,?,?)',(str(date.today()),k,t))
 c.execute("delete from missions where kind='handwriting'"); c.commit(); c.close()
@app.on_event('startup')
def start(): init()
def log(msg):
 c=db(); c.execute('insert into activity(message,created_at) values(?,?)',(msg,datetime.now().isoformat(timespec='seconds'))); c.commit(); c.close()
STYLE='''<style>*{box-sizing:border-box}body{margin:0;background:#f1f5f9;color:#172554;font-family:system-ui}header{display:flex;justify-content:space-between;padding:18px 4%;align-items:center}.card{background:white;border:1px solid #dbe3ee;border-radius:18px;padding:20px;box-shadow:0 8px 24px #17255412}.grid{display:grid;grid-template-columns:270px 1fr;gap:18px;padding:0 4% 30px}.nav button{display:block;width:100%;margin:8px 0;text-align:left}.pane[hidden],.tab[hidden]{display:none}button{border:0;border-radius:10px;padding:11px 15px;background:#2563eb;color:white;font-weight:700;cursor:pointer}input,textarea{width:100%;padding:12px;border:2px solid #cbd5e1;border-radius:10px;margin:6px 0 14px}input[type=checkbox]{width:auto}.done{background:#16a34a!important}.problem{font-size:48px;text-align:center;font-weight:900}blockquote{background:#eff6ff;padding:15px;border-left:5px solid #60a5fa}.tabs{display:flex;gap:8px;padding:0 4% 15px;overflow:auto}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.review{display:grid;grid-template-columns:1fr 1fr;gap:15px;margin:15px 0}.review img{width:100%;max-height:450px;object-fit:contain}.good{color:#166534;background:#dcfce7;padding:10px}.try{color:#92400e;background:#fef3c7;padding:10px}.youtube-kids{
display:inline-block;
border-radius:10px;
padding:11px 15px;
background:#dc2626;
color:white;
font-weight:700;
text-decoration:none
}
.choice{
display:flex;
justify-content:center;
gap:12px;
flex-wrap:wrap
}
.reward-choices{
display:grid;
grid-template-columns:repeat(2,minmax(180px,260px));
justify-content:center;
gap:24px;
margin:30px auto
}

.reward-icon{
min-height:220px;
display:flex;
flex-direction:column;
align-items:center;
justify-content:center;
gap:14px;
border:0;
border-radius:24px;
padding:28px 20px;
color:white;
text-align:center;
text-decoration:none;
font:inherit;
font-weight:800;
cursor:pointer;
box-shadow:0 12px 25px rgba(15,23,42,.18);
transition:transform .15s ease,box-shadow .15s ease
}

.reward-icon:hover,
.reward-icon:focus-visible{
transform:translateY(-4px);
box-shadow:0 16px 30px rgba(15,23,42,.24)
}

.reward-icon:focus-visible{
outline:5px solid #fbbf24;
outline-offset:4px
}

.reward-symbol{
display:block;
font-size:82px;
line-height:1
}

.reward-name{
display:block;
font-size:24px
}

.computer-choice{
background:linear-gradient(145deg,#2563eb,#1d4ed8)
}

.youtube-choice{
background:linear-gradient(145deg,#ef4444,#b91c1c)
}

@media(max-width:600px){
.reward-choices{
grid-template-columns:1fr;
max-width:300px
}

.reward-icon{
min-height:175px
}

.reward-symbol{
font-size:66px
}
}

.login{max-width:420px;margin:10vh auto}@media(max-width:700px){.grid,.review{grid-template-columns:1fr}.stats{grid-template-columns:1fr 1fr}}
@media(max-width:700px){

.reward-only{
min-height:100vh;
display:grid;
grid-template-columns:repeat(2,220px);
align-content:center;
justify-content:center;
gap:24px;
padding:30px;
background:linear-gradient(145deg,#dbeafe,#f0fdf4)
}

.reward-only .feedback{
grid-column:1/-1;
text-align:center
}

.reward-icon{
min-height:190px;
display:flex;
flex-direction:column;
align-items:center;
justify-content:center;
gap:25px;
border:0;
border-radius:22px;
padding:22px 18px;
color:white;
text-align:center;
text-decoration:none;
font:inherit;
font-weight:900;
cursor:pointer;
box-shadow:0 18px 38px rgba(15,23,42,.24)
}

.reward-icon:hover,
.reward-icon:focus-visible{
transform:translateY(-6px);
box-shadow:0 24px 44px rgba(15,23,42,.32)
}

.reward-icon:focus-visible{
outline:6px solid #fbbf24;
outline-offset:6px
}

.reward-svg{
display:block;
width:88px;
height:74px
}

.reward-name{
display:block;
font-size:21px
}

.computer-choice{
background:linear-gradient(145deg,#2563eb,#1d4ed8)
}

.youtube-choice{
background:linear-gradient(145deg,#ef4444,#b91c1c)
}

.single-mission{
min-height:100vh;
display:grid;
place-items:center;
padding:25px;
background:linear-gradient(145deg,#dbeafe,#f0fdf4)
}

.mission-card{
width:min(720px,100%);
text-align:center;
padding:38px
}

.submit-mission{
font-size:18px;
padding:14px 24px
}

@media(max-width:700px){
.reward-only{
grid-template-columns:1fr;
align-content:start;
padding-top:30px
}

.reward-icon{
min-height:225px
}

.reward-svg{
width:110px;
height:95px
}

.reward-name{
font-size:26px
}
}

/* FINAL REWARD TILE SIZE OVERRIDE */
.reward-only {
    width: 100%;
    min-height: 100vh;
    display: flex !important;
    flex-direction: row !important;
    align-items: center !important;
    justify-content: center !important;
    flex-wrap: wrap !important;
    gap: 30px !important;
    padding: 30px !important;
    background: linear-gradient(145deg, #dbeafe, #f0fdf4);
}

.reward-only .reward-icon {
    width: 260px !important;
    height: 230px !important;
    min-width: 260px !important;
    max-width: 260px !important;
    min-height: 230px !important;
    max-height: 230px !important;
    flex: 0 0 260px !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 16px !important;
    margin: 0 !important;
    padding: 24px !important;
    border-radius: 24px !important;
    overflow: hidden !important;
}

.reward-only .reward-svg {
    display: block !important;
    width: 105px !important;
    height: 90px !important;
    max-width: 105px !important;
    max-height: 90px !important;
    flex: none !important;
}

.reward-only .reward-name {
    display: block !important;
    font-size: 22px !important;
    line-height: 1.2 !important;
    white-space: nowrap !important;
}

.reward-only .feedback {
    flex-basis: 100% !important;
    width: 100% !important;
    text-align: center !important;
}

@media (max-width: 620px) {
    .reward-only {
        flex-direction: column !important;
    }

    .reward-only .reward-icon {
        width: 230px !important;
        min-width: 230px !important;
        max-width: 230px !important;
        flex-basis: 230px !important;
        height: 190px !important;
        min-height: 190px !important;
        max-height: 190px !important;
    }

    .reward-only .reward-svg {
        width: 85px !important;
        height: 72px !important;
    }
}


/* FIXED REWARD SCREEN - NO SVG */
.reward-only {
    width: 100% !important;
    min-height: 100vh !important;
    margin: 0 !important;
    padding: 24px !important;
    display: flex !important;
    flex-direction: row !important;
    align-items: center !important;
    justify-content: center !important;
    flex-wrap: wrap !important;
    gap: 28px !important;
    overflow: hidden !important;
    background: linear-gradient(145deg, #dbeafe, #f0fdf4) !important;
}

.reward-only .reward-icon {
    box-sizing: border-box !important;
    width: 250px !important;
    height: 210px !important;
    min-width: 250px !important;
    max-width: 250px !important;
    min-height: 210px !important;
    max-height: 210px !important;
    flex: 0 0 250px !important;
    margin: 0 !important;
    padding: 24px !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 18px !important;
    border: 0 !important;
    border-radius: 24px !important;
    overflow: hidden !important;
    color: #ffffff !important;
    text-align: center !important;
    text-decoration: none !important;
    font: inherit !important;
    font-weight: 800 !important;
    cursor: pointer !important;
    box-shadow: 0 12px 26px rgba(15, 23, 42, .20) !important;
}

.reward-only .youtube-choice {
    background: linear-gradient(145deg, #ef4444, #b91c1c) !important;
}

.reward-only .computer-choice {
    background: linear-gradient(145deg, #2563eb, #1d4ed8) !important;
}

.reward-only .reward-name {
    display: block !important;
    margin: 0 !important;
    font-size: 22px !important;
    line-height: 1.2 !important;
    white-space: nowrap !important;
}

/* YouTube icon */
.css-youtube-icon {
    position: relative !important;
    display: block !important;
    flex: none !important;
    width: 105px !important;
    height: 72px !important;
    min-width: 105px !important;
    max-width: 105px !important;
    min-height: 72px !important;
    max-height: 72px !important;
    border-radius: 18px !important;
    background: #ffffff !important;
}

.css-play-triangle {
    position: absolute !important;
    top: 19px !important;
    left: 43px !important;
    width: 0 !important;
    height: 0 !important;
    border-top: 17px solid transparent !important;
    border-bottom: 17px solid transparent !important;
    border-left: 27px solid #dc2626 !important;
}

/* Computer icon */
.css-computer-icon {
    position: relative !important;
    display: block !important;
    flex: none !important;
    width: 110px !important;
    height: 86px !important;
    min-width: 110px !important;
    max-width: 110px !important;
    min-height: 86px !important;
    max-height: 86px !important;
}

.css-computer-screen {
    position: absolute !important;
    top: 0 !important;
    left: 5px !important;
    display: block !important;
    width: 100px !important;
    height: 65px !important;
    border: 7px solid #ffffff !important;
    border-radius: 8px !important;
    background: #bfdbfe !important;
}

.css-computer-stand {
    position: absolute !important;
    bottom: 0 !important;
    left: 28px !important;
    display: block !important;
    width: 54px !important;
    height: 9px !important;
    border-radius: 5px !important;
    background: #ffffff !important;
}

.css-computer-stand::before {
    content: "" !important;
    position: absolute !important;
    bottom: 8px !important;
    left: 22px !important;
    width: 10px !important;
    height: 12px !important;
    background: #ffffff !important;
}

.reward-only .feedback {
    flex: 0 0 100% !important;
    width: 100% !important;
    text-align: center !important;
}

@media (max-width: 600px) {
    .reward-only {
        flex-direction: column !important;
    }

    .reward-only .reward-icon {
        width: 225px !important;
        min-width: 225px !important;
        max-width: 225px !important;
        flex-basis: 225px !important;
        height: 180px !important;
        min-height: 180px !important;
        max-height: 180px !important;
    }
}


/* CLEAN REWARD SCREEN VERSION 2 */

#reward-screen-v2 {
    box-sizing: border-box !important;
    width: 100% !important;
    min-height: 100vh !important;
    margin: 0 !important;
    padding: 32px !important;

    display: grid !important;
    grid-template-columns: 260px 260px !important;
    grid-template-rows: 220px auto !important;
    align-content: center !important;
    justify-content: center !important;
    align-items: stretch !important;
    gap: 30px !important;

    background:
        linear-gradient(
            145deg,
            #dbeafe 0%,
            #eff6ff 50%,
            #dcfce7 100%
        ) !important;

    overflow: hidden !important;
}

#reward-screen-v2 .reward-tile-v2 {
    box-sizing: border-box !important;

    width: 260px !important;
    height: 220px !important;
    min-width: 260px !important;
    max-width: 260px !important;
    min-height: 220px !important;
    max-height: 220px !important;

    margin: 0 !important;
    padding: 24px !important;

    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 18px !important;

    position: relative !important;

    border: 0 !important;
    border-radius: 24px !important;

    color: #ffffff !important;
    text-align: center !important;
    text-decoration: none !important;
    font-family: system-ui, sans-serif !important;
    font-weight: 800 !important;

    cursor: pointer !important;
    overflow: hidden !important;

    box-shadow:
        0 14px 28px rgba(15, 23, 42, .22) !important;
}

#youtube-tile-v2 {
    background:
        linear-gradient(
            145deg,
            #ef4444,
            #b91c1c
        ) !important;
}

#computer-tile-v2 {
    background:
        linear-gradient(
            145deg,
            #3b82f6,
            #1d4ed8
        ) !important;
}

#reward-screen-v2 .reward-label-v2 {
    display: block !important;
    width: auto !important;
    height: auto !important;

    margin: 0 !important;
    padding: 0 !important;

    color: #ffffff !important;
    font-size: 23px !important;
    line-height: 1.2 !important;
    font-weight: 800 !important;
    white-space: nowrap !important;
}

/* Fixed YouTube icon */

#reward-screen-v2 .youtube-logo-v2 {
    box-sizing: border-box !important;
    position: relative !important;

    display: block !important;
    flex: none !important;

    width: 110px !important;
    height: 76px !important;
    min-width: 110px !important;
    max-width: 110px !important;
    min-height: 76px !important;
    max-height: 76px !important;

    border-radius: 20px !important;
    background: #ffffff !important;
}

#reward-screen-v2 .youtube-play-v2 {
    position: absolute !important;

    display: block !important;

    top: 20px !important;
    left: 44px !important;

    width: 0 !important;
    height: 0 !important;

    border-top:
        18px solid transparent !important;

    border-bottom:
        18px solid transparent !important;

    border-left:
        30px solid #dc2626 !important;
}

/* Fixed computer icon */

#reward-screen-v2 .computer-logo-v2 {
    box-sizing: border-box !important;
    position: relative !important;

    display: block !important;
    flex: none !important;

    width: 116px !important;
    height: 92px !important;
    min-width: 116px !important;
    max-width: 116px !important;
    min-height: 92px !important;
    max-height: 92px !important;
}

#reward-screen-v2 .computer-screen-v2 {
    box-sizing: border-box !important;
    position: absolute !important;

    display: block !important;

    top: 0 !important;
    left: 5px !important;

    width: 106px !important;
    height: 68px !important;

    border: 7px solid #ffffff !important;
    border-radius: 9px !important;

    background: #bfdbfe !important;
}

#reward-screen-v2 .computer-neck-v2 {
    position: absolute !important;

    display: block !important;

    left: 51px !important;
    top: 67px !important;

    width: 14px !important;
    height: 14px !important;

    background: #ffffff !important;
}

#reward-screen-v2 .computer-base-v2 {
    position: absolute !important;

    display: block !important;

    left: 30px !important;
    bottom: 0 !important;

    width: 56px !important;
    height: 10px !important;

    border-radius: 5px !important;
    background: #ffffff !important;
}

#reward-feedback-v2 {
    grid-column: 1 / -1 !important;

    min-height: 28px !important;
    margin: 0 !important;
    padding: 0 !important;

    color: #172554 !important;
    text-align: center !important;
    font-size: 16px !important;
    font-weight: 700 !important;
}

#reward-screen-v2 .reward-tile-v2:hover,
#reward-screen-v2 .reward-tile-v2:focus-visible {
    transform: translateY(-4px) !important;

    box-shadow:
        0 18px 34px rgba(15, 23, 42, .30) !important;
}

#reward-screen-v2 .reward-tile-v2:focus-visible {
    outline: 5px solid #fbbf24 !important;
    outline-offset: 5px !important;
}

@media (max-width: 620px) {
    #reward-screen-v2 {
        grid-template-columns: 230px !important;
        grid-template-rows:
            190px
            190px
            auto !important;

        align-content: start !important;
        padding-top: 30px !important;
    }

    #reward-screen-v2 .reward-tile-v2 {
        width: 230px !important;
        height: 190px !important;
        min-width: 230px !important;
        max-width: 230px !important;
        min-height: 190px !important;
        max-height: 190px !important;
    }
}

</style>'''
def page(body,title='Lesson Gate'): return '<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1"><title>'+title+'</title>'+STYLE+'</head><body>'+body+'</body></html>'
@app.get('/',response_class=HTMLResponse)
def child():
 ms = missions()

 if complete():
  body = """
  <main id="reward-screen-v2">

   <a
      id="youtube-tile-v2"
      class="reward-tile-v2"
      href="/youtube-kids"
      aria-label="Open YouTube Kids">

      <span class="youtube-logo-v2" aria-hidden="true">
       <span class="youtube-play-v2"></span>
      </span>

      <span class="reward-label-v2">
       YouTube Kids
      </span>
   </a>

   <button
      id="computer-tile-v2"
      class="reward-tile-v2"
      type="button"
      onclick="connectVM()"
      aria-label="Open my computer">

      <span class="computer-logo-v2" aria-hidden="true">
       <span class="computer-screen-v2"></span>
       <span class="computer-neck-v2"></span>
       <span class="computer-base-v2"></span>
      </span>

      <span class="reward-label-v2">
       My Computer
      </span>
   </button>

   <p id="reward-feedback-v2"></p>

  </main>

  <script>
  async function connectVM() {
      const feedback =
          document.getElementById('reward-feedback-v2');

      feedback.textContent = 'Connecting...';

      try {
          const response = await fetch('/connect', {
              method: 'POST'
          });

          const data = await response.json();

          feedback.textContent =
              data.message || 'Connecting...';
      }
      catch (error) {
          feedback.textContent =
              'Unable to open the computer. Ask a parent for help.';
      }
  }
  </script>
  """

  return page(body)

 pending = next(
     (mission for mission in ms if mission['status'] != 'complete'),
     None
 )

 if not pending:
  return page("""
  <main class="single-mission">
   <section class="card mission-card">
    <h1>No mission assigned</h1>
    <p>Ask a parent to create today's mission.</p>
   </section>
  </main>
  """)

 kind = pending['kind']

 if kind == 'math':
  content = f"""
   <h1>Math Mission</h1>
   <div class="problem">
    {html.escape(setting('math_prompt', '38 + 25 = ?'))}
   </div>
   <input
      id="mission-answer"
      type="number"
      aria-label="Math answer">
  """

 elif kind == 'typing':
  content = f"""
   <h1>Typing Mission</h1>
   <p>Copy the sentence carefully.</p>
   <blockquote>
    {html.escape(
        setting(
            'typing_prompt',
            'The little green frog jumped over the rock.'
        )
    )}
   </blockquote>
   <textarea
      id="mission-answer"
      aria-label="Typing answer"></textarea>
  """

 elif kind == 'spelling':
  content = f"""
   <h1>Spelling Mission</h1>
   <p>
    {html.escape(
        setting(
            'spelling_prompt',
            'A place where you learn'
        )
    )}
   </p>
   <input
      id="mission-answer"
      type="text"
      autocomplete="off"
      aria-label="Spelling answer">
  """

 else:
  content = """
   <h1>Mission unavailable</h1>
   <p>Ask a parent to choose another mission.</p>
  """

 body = f"""
 <main class="single-mission">

  <section class="card mission-card">

   {content}

   <button
      type="button"
      class="submit-mission"
      onclick="submitMission('{kind}')">
      Check My Work
   </button>

   <p
      class="feedback"
      id="mission-feedback"></p>

  </section>

 </main>

 <script>
 async function submitMission(kind) {{
     const answer =
         document.getElementById('mission-answer').value;

     const response = await fetch('/answer/' + kind, {{
         method: 'POST',
         headers: {{
             'Content-Type': 'application/json'
         }},
         body: JSON.stringify({{
             answer: answer
         }})
     }});

     const data = await response.json();

     const feedback =
         document.getElementById('mission-feedback');

     feedback.textContent = data.message;
     feedback.className =
         'feedback ' + (data.ok ? 'good' : 'try');

     if (data.ok) {{
         setTimeout(() => {{
             window.location.replace('/');
         }}, 700);
     }}
 }}
 </script>
 """

 return page(body)

@app.post('/answer/{kind}')
async def answer(kind:str,req:Request):
 d=await req.json(); a=str(d.get('answer','')); ok=False; score=0
 if kind=='math': ok=a.strip().lower()==setting('math_answer','63').strip().lower(); score=100 if ok else 0
 elif kind=='spelling': ok=a.strip().lower()==setting('spelling_answer','school').strip().lower(); score=100 if ok else 0
 elif kind=='typing':
  target=setting('typing_prompt','The little green frog jumped over the rock.'); good=sum(i<len(target) and ch==target[i] for i,ch in enumerate(a)); score=round(good/max(len(target),len(a),1)*100); ok=score>=int(setting('typing_accuracy','90'))
 else: raise HTTPException(404)
 if ok:
  c=db(); c.execute("update missions set status='complete',score=? where day=? and kind=?",(score,str(date.today()),kind)); c.commit(); c.close(); log(kind+' completed')
 return {'ok':ok,'message':('Great job! ' if ok else 'Try again. ')+('Accuracy '+str(score)+'%' if kind=='typing' else '')}
@app.post('/handwriting')
async def handwriting(file:UploadFile=File(...)):
 raw=await file.read()
 if file.content_type not in ('image/jpeg','image/png') or len(raw)>8000000: raise HTTPException(400,'Use JPG/PNG under 8 MB')
 name=datetime.now().strftime('%Y%m%d%H%M%S%f')+('.png' if file.content_type=='image/png' else '.jpg'); (UP/name).write_bytes(raw); c=db(); m=c.execute("select id from missions where day=? and kind='handwriting'",(str(date.today()),)).fetchone()[0]; c.execute('insert into submissions(mission_id,file_name,created_at) values(?,?,?)',(m,name,datetime.now().isoformat())); c.execute("update missions set status='review' where id=?",(m,)); c.commit(); c.close(); log('Handwriting submitted'); return RedirectResponse('/',303)
def auth(r): return r.session.get('parent')
@app.get('/parent',response_class=HTMLResponse)
def parent(r:Request):
 if not auth(r): return page('<main class="login card"><h1>Parent access</h1><form action=/login method=post><label>Password<input type=password name=password></label><label>or PIN<input type=password name=pin></label><button>Open dashboard</button></form></main>','Parent Login')
 c=db(); subs=[dict(x) for x in c.execute('select s.*,m.title from submissions s join missions m on m.id=s.mission_id order by s.id desc')]; drafts=[dict(x) for x in c.execute('select * from ai_drafts order by id desc')]; acts=[dict(x) for x in c.execute('select * from activity order by id desc limit 20')]; c.close(); cards=''.join(f'<article class=card><small>{m["kind"]}</small><h3>{m["status"]}</h3><p>{m["score"]:.0f}%</p></article>' for m in missions()); reviews=''.join(f'<article class="card review"><img src=/upload/{s["file_name"]}><form action=/review/{s["id"]} method=post><h3>{s["title"]}</h3><p>Status: {s["status"]}</p><textarea name=feedback placeholder="Feedback">{s["feedback"]}</textarea><button name=action value=approve>Approve</button> <button name=action value=correction>Request correction</button></form></article>' for s in subs) or '<p>No submissions.</p>'; draft_cards=''.join('<article class=card><h3>'+html.escape(d["topic"] or d["subject"])+'</h3><p>Status: '+html.escape(d["status"])+'</p><pre>'+html.escape(d["content"])+'</pre><form action=/ai/approve/'+str(d["id"])+' method=post><button>Approve and publish</button></form></article>' for d in drafts) or '<p>No AI drafts yet.</p>'; activity=''.join(f'<p>{a["message"]} <small>{a["created_at"]}</small></p>' for a in acts)
 body=f'''<header><h1>Parent Control Center</h1><form action=/logout method=post><button>Child screen</button></form></header><nav class=tabs><button onclick="tab('today')">Today</button><button onclick="tab('ai')">Claude Questions</button><button onclick="tab('settings')">Settings</button><button onclick="tab('reports')">Weekly Report</button></nav><main style="padding:0 4%"><section class=tab id=today><div class=stats>{cards}</div><article class=card><h2>Activity</h2>{activity}</article></section><section class=tab id=ai hidden><article class=card><h2>Generate questions with Claude</h2><p>Create a parent-reviewed draft. Nothing appears for the child until you approve it.</p><form action=/ai/generate method=post enctype=multipart/form-data><label>Subject<select name=subject><option value=math>Math</option><option value=spelling>Spelling</option><option value=typing>Typing</option></select></label><label>What is he learning?<textarea name=topic required placeholder="Two-digit addition with regrouping"></textarea></label><label>Optional homework photo<input type=file name=file accept="image/jpeg,image/png"></label><button>Generate draft</button></form></article>{draft_cards}</section><section class=tab id=settings hidden><article class=card><h2>Settings</h2><form action=/settings method=post><label>Child name<input name=child_name value="{setting('child_name')}"></label><label>Typing accuracy<input type=number min=1 max=100 name=typing_accuracy value="{setting('typing_accuracy')}"></label><label>VM minutes<input type=number min=1 max=240 name=vm_minutes value="{setting('vm_minutes')}"></label><button>Save</button></form></article></section><section class=tab id=reports hidden><h2>Weekly Progress</h2><div id=report class=stats></div><button onclick=print()>Print</button></section></main><script>function tab(id){{document.querySelectorAll('.tab').forEach(x=>x.hidden=x.id!==id);location.hash=id}}tab(location.hash.slice(1)||'today');fetch('/report').then(x=>x.json()).then(d=>report.innerHTML=`<article class=card><h3>${{d.completed}}/${{d.assigned}}</h3><p>Completed</p></article><article class=card><h3>${{d.average}}%</h3><p>Average score</p></article><article class=card><h3>${{d.period}}</h3><p>Report period</p></article>`)</script>'''; return page(body,'Parent Dashboard')
@app.post('/login')
def login(r:Request,password:str=Form(''),pin:str=Form('')):
 if password==os.getenv('PARENT_PASSWORD','change-me-now') or pin==os.getenv('PARENT_PIN','2468'): r.session['parent']=True; return RedirectResponse('/parent',303)
 raise HTTPException(401,'Incorrect login')
@app.post('/logout')
def logout(r:Request): r.session.clear(); return RedirectResponse('/',303)
@app.get('/upload/{name}')
def upload(r:Request,name:str):
 if not auth(r): raise HTTPException(403)
 p=UP/Path(name).name
 if not p.exists(): raise HTTPException(404)
 return FileResponse(p)
@app.post('/review/{sid}')
def review(r:Request,sid:int,action:str=Form(...),feedback:str=Form('')):
 if not auth(r): raise HTTPException(403)
 c=db(); s=c.execute('select * from submissions where id=?',(sid,)).fetchone(); status='approved' if action=='approve' else 'correction'; c.execute('update submissions set status=?,feedback=? where id=?',(status,feedback,sid)); c.execute('update missions set status=? where id=?',('complete' if action=='approve' else 'pending',s['mission_id'])); c.commit(); c.close(); log('Handwriting '+status); return RedirectResponse('/parent#reviews',303)
@app.post('/settings')
def settings(r:Request,child_name:str=Form(...),typing_accuracy:int=Form(...),vm_minutes:int=Form(...)):
 if not auth(r): raise HTTPException(403)
 c=db()
 for k,v in {'child_name':child_name[:40],'typing_accuracy':str(max(1,min(100,typing_accuracy))),'vm_minutes':str(max(1,min(240,vm_minutes)))}.items(): c.execute('insert or replace into settings values(?,?)',(k,v))
 c.commit(); c.close(); return RedirectResponse('/parent#settings',303)
@app.get('/report')
def report(r:Request):
 if not auth(r): raise HTTPException(403)
 start=str(date.today()-timedelta(days=6)); c=db(); rows=c.execute('select * from missions where day>=?',(start,)).fetchall(); c.close(); scores=[x['score'] for x in rows if x['score']>0]; return {'period':start+' to '+str(date.today()),'completed':sum(x['status']=='complete' for x in rows),'assigned':len(rows),'average':round(sum(scores)/len(scores),1) if scores else 0}
@app.post('/connect')
def connect():
 if not complete(): raise HTTPException(403,'Missions incomplete')
 if os.getenv('ALLOW_RDP_LAUNCH','false').lower()!='true': return {'message':'Safe test mode. Set ALLOW_RDP_LAUNCH=true after configuring the VM.'}
 binary=os.getenv('RDP_BINARY','xfreerdp3'); host=os.getenv('VM_HOST',''); user=os.getenv('VM_USERNAME','')
 if not shutil.which(binary) or not host or not user: raise HTTPException(500,'Check RDP settings')
 subprocess.Popen([binary,'/v:'+host+':'+os.getenv('VM_PORT','3389'),'/u:'+user,'/f','/cert:tofu','-clipboard'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); log('VM launched'); return {'message':'Connecting to the VM...'}

@app.post('/ai/generate')
async def ai_generate(r:Request, subject:str=Form(...), topic:str=Form(...), file:UploadFile|None=File(None)):
 if not auth(r): raise HTTPException(403)
 if subject not in ('math','spelling','typing'): raise HTTPException(400,'Unsupported subject')
 key=os.getenv('ANTHROPIC_API_KEY','')
 if not key: raise HTTPException(400,'Add ANTHROPIC_API_KEY to .env')
 from anthropic import Anthropic
 schema={'type':'object','properties':{'subject':{'type':'string','enum':['math','spelling','typing']},'topic':{'type':'string'},'prompt':{'type':'string'},'answer':{'type':'string'},'hint':{'type':'string'},'explanation':{'type':'string'}},'required':['subject','topic','prompt','answer','hint','explanation'],'additionalProperties':False}
 content=[]
 if file and file.filename:
  raw=await file.read()
  if file.content_type not in ('image/jpeg','image/png') or len(raw)>8000000: raise HTTPException(400,'Use JPG/PNG under 8 MB')
  content.append({'type':'image','source':{'type':'base64','media_type':file.content_type,'data':base64.b64encode(raw).decode()}})
 content.append({'type':'text','text':f'Create one original, age-appropriate {subject} practice item for an 8-year-old studying: {topic}. Do not copy a photographed worksheet. For typing, prompt and answer must be the same sentence. Provide a short hint and explanation. Return only the requested schema.'})
 client=Anthropic(api_key=key)
 msg=client.messages.create(model=os.getenv('CLAUDE_MODEL','claude-sonnet-5-5'),max_tokens=1200,output_config={'format':{'type':'json_schema','schema':schema}},messages=[{'role':'user','content':content}])
 result=json.loads(msg.content[0].text)
 c=db(); c.execute('insert into ai_drafts(subject,topic,content,created_at) values(?,?,?,?)',(subject,topic,json.dumps(result,ensure_ascii=False),datetime.now().isoformat(timespec='seconds'))); c.commit(); c.close(); log('Claude question draft generated'); return RedirectResponse('/parent#ai',303)
@app.post('/ai/approve/{did}')
def ai_approve(r:Request,did:int):
 if not auth(r): raise HTTPException(403)
 c=db(); row=c.execute('select * from ai_drafts where id=?',(did,)).fetchone()
 if not row: c.close(); raise HTTPException(404)
 d=json.loads(row['content']); subject=d['subject']; prompt=d['prompt']; answer=d['answer']
 c.execute('insert or replace into settings values(?,?)',(subject+'_prompt',prompt)); c.execute('insert or replace into settings values(?,?)',(subject+'_answer',answer)); c.execute("update ai_drafts set status='approved' where id=?",(did,)); c.execute("update missions set status='pending',score=0 where day=? and kind=?",(str(date.today()),subject)); c.commit(); c.close(); log('Claude '+subject+' question approved and published'); return RedirectResponse('/parent#ai',303)


@app.get('/youtube-kids')
def youtube_kids():
    if not complete():
        raise HTTPException(
            status_code=403,
            detail='Complete all learning missions first'
        )

    log('YouTube Kids opened')
    return RedirectResponse(
        'https://families.youtube.com/',
        status_code=302
    )

@app.get('/youtube-kids')
def youtube_kids():
    if not complete():
        raise HTTPException(
            status_code=403,
            detail='Complete all learning missions first'
        )

    log('YouTube Kids opened')

    return RedirectResponse(
        'https://families.youtube.com/',
        status_code=302
    )

@app.get('/youtube-kids')
def youtube_kids():
    if not complete():
        raise HTTPException(
            status_code=403,
            detail='Complete the assigned mission first'
        )

    log('YouTube Kids opened')

    return RedirectResponse(
        'https://families.youtube.com/',
        status_code=302
    )

@app.get('/youtube-kids')
def youtube_kids():
    if not complete():
        raise HTTPException(
            status_code=403,
            detail='Complete the assigned mission first'
        )

    log('YouTube Kids opened')

    return RedirectResponse(
        'https://families.youtube.com/',
        status_code=302
    )
