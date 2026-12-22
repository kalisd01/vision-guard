"""Makes ../Arivien-Handbook.pdf from problems.py with Chrome or Edge:
python handbook.py"""
import html
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from areas import MAX, PRESETS
from problems import BY_CODE, PLACES, PROBLEMS, SECTIONS

HERE = Path(__file__).parent
E = html.escape
VERSION = "December 2026"


def code(c):
    return f'<a class="c" href="#{c}">{c}</a>'


def link(text):
    """Turn (S9) and the like into links."""
    import re
    return re.sub(r"\b([SCDANPLRX]\d{1,2})\b", lambda m: code(m[1]) if m[1] in BY_CODE else m[1], E(text))


def problem(p):
    return (f'<article id="{p["code"]}"><h3><span class="c">{p["code"]}</span>{E(p["title"])}</h3><p class="see">{link(p["see"])}</p>'
            f'<ol>{"".join(f"<li>{link(s)}</li>" for s in p["do"])}</ol>' + (f'<p class="pre"><b>To prevent it:</b> {link(p["prevent"])}</p>' if p["prevent"] else "") + "</article>")


LIGHTS = [("Health is red: detection or engine", "D1", "Watch the critical places by eye until it is green."), ("One camera is dark", "C1", "Check power and cable, then the address."),
          ("All cameras are dark", "S9", "Look for a power cut, the router and the switch."), ("The page does not open", "S1", "Double-click start.bat and wait one minute."),
          ("Someone was there and no alert came", "A1", "The camera's page says why."), ("The phone is silent", "N5", "Send a test from Settings."),
          ("A door opened by itself", "L7", "Send someone to the door first."), ("Fire or danger", "L8", "Leave. Doors must open by hand.")]
ROUTINE = [("Every day", ["Look at Health once: it should be green.", "Read the daily message on the phone. If it is missing, check the computer."]),
           ("Every week", ["Walk through each guarded area. Check the alert, the sound and the phone message.", "Look at each picture: sharp, clean, right direction?"]),
           ("Every month", ["Clean the lenses. Check the clock (S11) and free disk space (R1).", "Remove people who left, and disconnect lost phones (N6).", "Unlock each door once from Arivien and once by hand."]),
           ("Every six months", ["Pull the power plug of the router for a minute and see that everything comes back.", "Test the UPS and lock batteries. Change camera passwords.", "Install Windows, driver and camera updates, then repeat the weekly test."])]
CSS = """
@font-face{font-family:Hanken;src:url(FONT) format("woff2");font-weight:400 700}
@page{size:A4;margin:19mm 18mm 20mm;@bottom-left{content:"Arivien Vision Handbook";font:9pt Hanken;color:#5c7173}@bottom-right{content:counter(page);font:9pt Hanken;color:#5c7173}}
@page cover{margin:0;@bottom-left{content:none}@bottom-right{content:none}}
*{box-sizing:border-box}body{margin:0;font:10.4pt/1.5 Hanken,"Segoe UI",sans-serif;color:#0d1f22;-webkit-print-color-adjust:exact;print-color-adjust:exact}
a{color:inherit;text-decoration:none}p{margin:0 0 7pt}h1{font-size:25pt;line-height:1.1;letter-spacing:-.02em;margin:0 0 6pt;font-weight:650}h2{font-size:14pt;margin:16pt 0 6pt;font-weight:650}
.cover{page:cover;height:296.5mm;background:#0a1416;color:#eef5f4;padding:26mm 22mm;display:flex;flex-direction:column;overflow:hidden;position:relative}.cover h1{font-size:50pt;line-height:1;margin:0}.cover p{font-size:15pt;color:#b9cccd;max-width:112mm;margin-top:9mm;line-height:1.4}.cover .mark svg{width:150mm;height:150mm;display:block}.cover .mark{position:absolute;left:92mm;top:150mm;width:150mm;height:146mm}.cover small{margin-top:auto;font-size:10.5pt;color:#b9cccd;position:relative}
.cover .name{display:flex;align-items:center;gap:5mm;font-size:16pt;font-weight:650;margin-bottom:34mm}.cover .name svg{width:14mm;height:14mm}
.page{break-before:page}.lead{font-size:12pt;color:#3d5557;margin-bottom:12pt}
.c{display:inline-block;background:#d5f3ec;color:#063b33;border-radius:4pt;padding:0 5pt;font-weight:650;white-space:nowrap}
table{border-collapse:collapse;width:100%}td{padding:7pt 8pt 7pt 0;border-bottom:.6pt solid #d3dedf;vertical-align:top}td:first-child{font-weight:600}
.toc{font-size:9pt;line-height:1.35}.toc a{display:flex;gap:8pt;padding:1.9pt 0;break-inside:avoid}.toc .c{width:27pt;text-align:center;align-self:flex-start;flex:none}.toc h2{margin:8pt 0 2pt;font-size:10.6pt;break-after:avoid}.toc{columns:2;column-gap:12mm}.toc section:first-child h2{margin-top:0}
.sec{background:#0a1416;color:#eef5f4;border-radius:9pt;padding:13pt 16pt;margin-bottom:14pt}.flow{margin-top:24pt}.sec{break-inside:avoid;break-after:avoid}.sec h1{font-size:21pt}.sec p{margin:0;color:#b9cccd}
article{break-inside:avoid;margin-bottom:14pt;padding-bottom:12pt;border-bottom:.6pt solid #d3dedf}h3{font-size:12.6pt;margin:0 0 3pt;display:flex;gap:8pt;align-items:baseline;font-weight:650}.see{color:#3d5557;margin-bottom:5pt}ol,ul{margin:0;padding-left:16pt}li{margin:2.6pt 0;padding-left:2pt}.pre{background:#eef6f4;border-radius:6pt;padding:6pt 9pt;margin:7pt 0 0}
.place{break-inside:avoid;margin-bottom:18pt}.place h2{margin-top:0;display:flex;justify-content:space-between}.place h2 span{font-weight:400;font-size:10.4pt;color:#3d5557}.place table{margin-top:6pt}.place td{padding:4pt 0}.place td:last-child{text-align:right}
.setup{break-inside:avoid}.setup h2{margin:11pt 0 0}.setup td{padding:4.5pt 9pt 4.5pt 0;font-size:9.6pt;line-height:1.4}.setup td:nth-child(1){width:27%}.setup td:nth-child(2){width:27%}
.box{background:#ffe3df;border-radius:9pt;padding:11pt 14pt;margin-top:14pt}.fill td{height:25pt}.fill td:first-child{width:46%}
"""
MARK = '<svg viewBox="0 0 32 32"><path d="M13.6 4h4.8L30 28h-5.6L16 10.2 7.6 28H2z" fill="{a}"/><circle cx="16" cy="23.4" r="4.6" fill="{b}"/><circle cx="16" cy="23.4" r="1.7" fill="#0a1416"/></svg>'


def page():
    toc = "".join(f'<section><h2>{E(n)}</h2>' + "".join(f'<a href="#{p["code"]}"><span class="c">{p["code"]}</span>{E(p["title"])}</a>' for p in PROBLEMS if p["code"][0] == k) + "</section>"
                  for k, (n, _) in SECTIONS.items())
    places = "".join(f'<div class="place"><h2>{E(n)}<span>{E(kind)}</span></h2><ul>{"".join(f"<li>{link(t)}</li>" for t in tips)}</ul><table>'
                     + "".join(f"<tr><td>{E(t)}</td><td>{code(c)}</td></tr>" for t, c in rows) + "</table></div>" for n, kind, tips, rows in PLACES)
    does = lambda a: ("Counts " if a["mode"] == "log" else "Alerts when there are no " if a["mode"] == "empty" else "Alerts for ") + (
        "a person close to a forklift" if a["together"] else " and ".join(dict(person="people", vehicle="vehicles", forklift="forklifts", animal="animals")[k] for k in a["what"])) + (f", {a['hours'][0]} to {a['hours'][1]}" if a["hours"] else "")
    setups = "".join(f'<section class="setup"><h2>{E(t)}</h2><table>' + "".join(f'<tr><td>{E(p["title"])}</td><td>{E(does(p["area"]))}</td><td>{E(p["draw"])}</td></tr>' for p in PRESETS if p["trade"] == t) + "</table></section>"
                     for t in dict.fromkeys(p["trade"] for p in PRESETS))
    body = "".join(f'<div class="{"page" if k == "S" else "flow"}"><div class="sec"><h1>{E(n)}</h1><p>{E(about)}</p></div>{"".join(problem(p) for p in PROBLEMS if p["code"][0] == k)}</div>' for k, (n, about) in SECTIONS.items())
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Arivien Vision Handbook</title><style>{CSS.replace("FONT", (HERE / "fonts" / "hanken.woff2").as_uri())}</style></head><body>
<div class="cover"><div class="name">{MARK.format(a="#eef5f4", b="#8fe3d2")}Arivien Vision</div><h1>When something<br>goes wrong</h1><p>{len(PROBLEMS)} problems with cameras, alerts, phones, doors and computers, and the steps that solve them.</p>
<div class="mark">{MARK.format(a="#16343a", b="#2b6d66")}</div><small>Handbook for owners and technicians, {VERSION}</small></div>
<div class="page"><h1>First five minutes</h1><p class="lead">Find the line that fits, do the step next to it, then open the numbered problem. The same numbers appear on the Health screen.</p>
<table>{"".join(f"<tr><td>{E(a)}</td><td>{E(t)}</td><td>{code(c)}</td></tr>" for a, c, t in LIGHTS)}</table>
<h2>If nothing fits</h2><ol><li>Open Arivien, press Health, and work from the top. Red comes first.</li><li>Type a simple word into the search field there, such as sound, dark or password.</li><li>Close both Arivien windows and double-click start.bat. Then restart the computer.</li><li>Press Save support file on the Health screen and send it to your technician. It contains no pictures, names, faces or passwords.</li></ol>
<div class="box"><b>Never rely on Arivien alone for safety.</b> It can miss people, lose power or lose the network. It does not replace a fire alarm, an emergency stop, a guard or a certified lock.</div></div>
<div class="page"><h1>All problems</h1><div class="toc">{toc}</div></div>
<div class="page"><h1>Your kind of place</h1><p class="lead">How to set it up, and what usually goes wrong there.</p>{places}</div>
<div class="page"><h1>Ready-made areas</h1><p class="lead">Open a camera, press Add area, choose one of these and draw it. A camera can have {MAX}.</p>{setups}</div>{body}
<div class="page"><h1>Keeping it healthy</h1><p class="lead">Most failures are found by looking before they matter.</p><table>{"".join(f'<tr><td style="width:27%">{E(w)}</td><td><ul>{"".join(f"<li>{link(t)}</li>" for t in ts)}</ul></td></tr>' for w, ts in ROUTINE)}</table>
<h2>What Arivien cannot do yet</h2><ul><li>Show the live picture on another computer or phone.</li><li>Detect helmets, masks, gloves, smoke, fire, sounds or number plates.</li><li>Tell whether someone is working. The time report shows time on camera only.</li><li>Open a door by itself. A person always confirms.</li></ul></div>
<div class="page"><h1>Contacts and settings</h1><p class="lead">Print this page, fill it in and keep it near the computer. Never write passwords here.</p><table class="fill">{"".join(f"<tr><td>{t}</td><td></td></tr>" for t in ("Technician, phone", "Electrician or lock installer, phone", "Internet provider, customer number", "Person responsible for data protection", "Where the computer stands", "Where the router and camera switch stand", "Where the spare keys are", "Who gets the phone messages", "Where the passwords are kept", "Camera 1, place and address", "Camera 2, place and address", "Camera 3, place and address", "Camera 4, place and address", "Last weekly test, date and name"))}</table></div></body></html>"""


def make(out):
    spots = [os.path.expandvars(p) for p in (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe", r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")]
    browser = next((p for p in spots if os.path.exists(p)), None) or sys.exit("Chrome or Edge is needed to make the PDF.")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        f = Path(t) / "handbook.html"
        f.write_text(page(), encoding="utf-8")
        subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--generate-pdf-document-outline", f"--user-data-dir={t}/p",
                        f"--print-to-pdf={out}", f.as_uri()], check=True, capture_output=True, timeout=90)
    print(out)


if __name__ == "__main__":
    make(HERE.parent / "Arivien-Handbook.pdf")
