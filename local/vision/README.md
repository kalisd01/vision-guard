# Arivien live screen (Windows PC, no Docker)

Watches webcams and CCTV (RTSP) cameras, recognises people, animals, vehicles
and objects, counts who comes in, and raises alerts through the Arivien engine.
Everything runs on this computer. Screen: http://localhost:8090

| Part | Used for |
|---|---|
| RF-DETR medium | Live detection (80 kinds of things) |
| OWLv2 | Finding forklifts, only where an area asks for them |
| YuNet and SFace | Finding and recognising faces |
| CLIP ViT-B/16 | Search in plain words, bird types, things you teach it |
| MiniCPM-V 4.7 1B | Alert descriptions and questions about a picture |
| Arivien engine | Alert rules, tower light, alert log |
| H.264 recording (PyAV) | Alert videos and optional non-stop recording |

**Something not working?** Open the **Health** screen, or the
[troubleshooting handbook (PDF)](../Arivien-Handbook.pdf). Both use the same
problem numbers. `handbook.py` builds the PDF from `problems.py`.

Alerts depend only on RF-DETR and fixed rules, never on MiniCPM-V.

## Try it on your PC

You need Windows 10 or 11, about 5 GB of free disk space, a webcam or CCTV
camera, and ideally a graphics card with 4 GB of memory. Without one it still
runs, but slowly: about 2 checks a second in total, shared by all cameras.

1. Install [Python 3.13](https://www.python.org/downloads/) if you don't have it.
2. Install WSL Ubuntu if you don't have it: open PowerShell as administrator,
   run `wsl --install -d Ubuntu`, restart, then open Ubuntu once and choose a
   user name.
3. Get this branch: `git clone -b live-screen https://github.com/txrunx/arivien-vision.git`
4. In the `local` folder, double-click **install.bat**. It downloads about
   2.5 GB, checks every file, and can be run again if it stops.
5. Double-click **start.bat**. The page opens at http://localhost:8090.
   MiniCPM-V needs up to a minute more before it answers questions.

The first start asks whether this is a home, a workplace or a public place. Your
webcam starts as a guarded area, so an alert as soon as you appear is correct
until you name yourself on the People screen.

Already installed an older version? Get the new code with `git pull` and run
**install.bat** once more; it only downloads what is new.

Port 8080 is the alert engine's own page for technicians. It has no camera picture. To stop, close the two Arivien windows.

If Windows warns about the .bat files, you can read them first: they only run
`install.ps1`, `setup-engine.sh`, `run-demo.sh` and `vision/app.py` from here.

### What to test, and what to send back

- Your pets and objects in **Test photos**: what did it get wrong?
- Walk in and out of a guarded area: was any alert missed or false?
- **Areas:** count by hand for a few minutes. Does the Areas screen agree?
- Forklifts and ambulances, if you have any: these were tested on very few photos.
- **Phone:** did the test message arrive, and how late?
- A real CCTV camera with **Add camera**: brand, model, and did it show a picture?
- Your graphics card, and the "checks/s" number under the picture.

Send wrong results with the photo only if you are happy to share it. Never post
camera addresses or passwords.

### Remove it

Delete the `arivien-webcam` folder in your Windows user folder, and
`~/arivien-run` inside Ubuntu.

## People

- **Home** and **Workplace** recognise faces. **Public place** recognises nobody
  and keeps no face data; areas still work.
- Each person has one ID. A stranger becomes "Visitor 12" and keeps that number
  when they return. Name them once and every camera knows them.
- For each person, choose where they may be. People allowed on a camera
  do not raise an alert there. Strangers, and people in the wrong place, do.
  Someone whose face is not seen counts as unknown after 3 seconds.
- **Time report** (Workplace, off at first): time on camera and time with a phone
  in view, per named person. It cannot tell whether someone is working.

Measured on public research photos, averaging several looks at faces 35 to 60
pixels wide: all 50 enrolled people were recognised, also in dim light, and none
of 201 strangers was mistaken for them. Real cameras are harder: high angles,
masks, helmets and faces under 30 pixels are often not recognised. Accuracy can
differ between groups of people, so test with your own.

**Do not open a door on a face alone.** A photo or phone screen held up to the
camera can pass for the person.

**Law:** face data is sensitive in most countries (GDPR in Europe, the DPDP Act
in India). Tell people, get their agreement, and check the rules on monitoring
staff before switching this on.

## What each camera can do

- Click a camera to open it. **Add area** offers 20 ready-made setups for shops,
  factories, warehouses, hospitals and offices; choose one and draw it on the
  picture. A camera can have 6 areas. **Ignore an area** is for a TV, poster or
  road that should never count.
- An area can **alert** when someone is in it, **count** who comes in, or alert
  when it has been **empty** too long. It can watch for people, vehicles,
  forklifts and animals, at certain hours, and after a waiting time.
- The **Areas** screen shows entries for each hour of a day, with pictures, and a
  CSV file for Excel. One person who leaves and comes back counts again.
- **Recordings:** every alert is saved from 5 seconds before to 5 seconds after,
  up to 2 minutes. Non-stop recording is off until you choose it. The oldest
  video is deleted at the limit you set (3 GB at first); **Keep** protects one.
- **Far-away people:** in pictures 700 pixels or taller, a second look zooms in
  where something moved. Choose the **Sharp** picture when adding a CCTV camera
  to use it.
- If detection stops or fails, an alert is raised and it tries to restart itself.

## Cameras

Up to 16 on one computer; how many run well depends on the graphics card.
**Add camera** offers:

- **Find cameras:** searches the network for cameras and recorders (ONVIF).
- **Enter an address:** RTSP, or an address that gives JPEG or MJPEG pictures.
  Knows the usual addresses of common makes.
- **Webcam**, or any camera that **Home Assistant** already shows.

Battery and cloud-only cameras (Ring, Blink, Arlo) give no direct picture. They
only work if Home Assistant can show them, and are too slow for restricted areas.

## Phone notifications

**Settings, Phone, Connect a phone** shows a code to scan with the free
[ntfy](https://ntfy.sh) app, or connects a Telegram bot. Then press **Send a
test**. Messages wait up to two hours if the internet is down.

Messages pass through ntfy.sh or Telegram. Pictures are off until you allow them.
Whoever has the code can read the messages, so treat it like a password. If a
phone is lost, press **Disconnect**. You can also use your own ntfy server.

## Doors

Works with locks that Home Assistant controls, Shelly relays, Hikvision and Dahua
door stations, and any lock with an HTTP address.

A face never opens a door. When someone you chose stands at the camera, Arivien
asks on the screen and on the phone, and a person presses **Unlock**. The phone
button is off until you allow it, works once, and expires after two minutes.
Every door must also open by hand and without power.

## Compared with Frigate

[Frigate](https://github.com/blakeblackshear/frigate) (MIT) is the more mature
choice for a dedicated Linux box with many cameras, and the Arivien engine works
with it (see the main README). This screen suits one Windows PC. Not here yet:
logins and viewing from other devices, sound detection, number plates, camera
movement (PTZ), and recording the camera's original video without re-encoding.

## Known limits

- Not yet tested with a real CCTV camera, smart lock or door station. The
  connections were only tested against small stand-in programs.
- MiniCPM-V can be wrong or make things up. Do not use it for safety decisions.
- Taught names work best for dogs, birds and objects. Different cats look very
  alike to the model. People have their own screen.
- No helmet or vest alerts. Those need a specially trained model.
- Two models must never use the graphics card at once from the same program
  (DirectML crashes the NVIDIA driver); `detector.GPU` guards this.

## Privacy

Alert pictures (latest 300), recordings, and sightings of people, animals and
vehicles (latest 3,000) are saved in `~/arivien-webcam`. They are not encrypted.
Face data, camera passwords, door settings and phone settings are, for this Windows user only. Visitors are
deleted after 30 days without a visit, time reports after 90. Deleting a person
deletes their face data, times and history. The screen only opens on the
computer it runs on. Check local rules before filming people, and tell them.

## Accuracy tests

`evaluate.py` and `evaluate_brain.py` score the models on COCO val2017 photos.
They need `instances_val2017.json` in `~/arivien-webcam/eval/annotations`; run
`evaluate.py` first, as it downloads the photos.

`python -m unittest discover -s local/vision` runs quick checks of tracking,
recording, recognising people and encryption, without a camera or models.
