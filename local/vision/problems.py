"""Every known problem and how to fix it. The Health screen and the PDF handbook
(handbook.py) are both made from this list, so their codes always match.
Each entry: code, title, what you see, what to do in order, how to prevent it."""

SECTIONS = {
    "S": ("Starting and the computer", "The page does not open, the computer sleeps, power cuts, moving to a new PC."),
    "C": ("Cameras", "No picture, wrong password, a camera that cannot be found, bad picture at night."),
    "D": ("Detection", "Detection has stopped, is slow, misses people or sees things that are not there."),
    "A": ("Alerts", "No alert when there should be one, or too many."),
    "N": ("Phone notifications", "Nothing arrives, messages arrive late, a phone was lost."),
    "P": ("People and faces", "Someone is not recognised, or is mistaken for someone else."),
    "L": ("Doors and locks", "The lock does not answer, refuses, or opens when it should not."),
    "R": ("Recordings and storage", "The disk is full, a video is missing or must be handed over."),
    "X": ("Privacy and security", "Someone asks about their data, or the computer is stolen."),
}


def p(code, title, see, do, prevent=""):
    return dict(code=code, title=title, see=see, do=do, prevent=prevent)


PROBLEMS = [
    # ------------------------------------------------------------ S
    p("S1", "The page does not open", "The browser says localhost refused to connect, or the page stays empty.", [
        "Look at the taskbar for two windows: Arivien engine and Arivien live screen. If one is missing, close the other and double-click start.bat.",
        "Wait one minute. The AI models need time to load.",
        "Type the address yourself: http://localhost:8090. The number 8080 is the engine's technical page and has no cameras.",
        "If the live screen window shows an error, take a photo of it and look up its text in this book.",
        "Run install.bat again. It repairs missing files and keeps your cameras, people and videos."],
      "Turn on Start with Windows in Settings."),
    p("S2", "It says Arivien is not installed yet", "start.bat stops with this message.", [
        "Double-click install.bat in the same folder and wait for DONE.",
        "Use the same Windows account that installed it. Every Windows account needs its own installation."]),
    p("S3", "The installation stops", "install.bat ends with an error, often during a download.", [
        "Check the internet connection, then run install.bat again. It continues where it stopped.",
        "Make sure drive C has at least 5 GB free.",
        "If it says a file does not match, the download was damaged. Run it again.",
        "On an office network, ask IT to allow huggingface.co, github.com, pypi.org and files.pythonhosted.org.",
        "If Python is missing, install Python 3.12 or 3.13 from python.org."]),
    p("S4", "Ubuntu or WSL is missing", "The engine window closes at once or mentions wsl or Ubuntu.", [
        "Right-click Start, open Terminal (Admin) and run: wsl --install -d Ubuntu",
        "Restart the computer, open Ubuntu once from the Start menu and choose a user name.",
        "If it says virtualization is off, turn on Intel VT-x or AMD-V in the computer's BIOS. A technician can do this in five minutes.",
        "Run install.bat again."]),
    p("S5", "The alert engine is not running", "Health shows the engine in red. Cameras still show a picture, but no area raises alerts.", [
        "Wait one minute. The engine restarts itself.",
        "If it stays red, close both Arivien windows and double-click start.bat.",
        "If the engine window says address already in use, restart the computer. An old copy is still running.",
        "Run install.bat again if it still does not start."],
      "Keep Problems switched on under Phone, so you are told within a minute."),
    p("S6", "It says Arivien is already running", "A second start stops with this message.", [
        "Nothing is wrong. Open http://localhost:8090.",
        "If that page does not open, restart the computer and start Arivien once."]),
    p("S7", "Arivien stopped by itself", "The page says Arivien has stopped, or a phone message says it restarted after a fault.", [
        "It restarts by itself within ten seconds. Check that the cameras are back.",
        "If it happens more than once a day, open Health and save the support file for your technician.",
        "Update the graphics driver from nvidia.com, amd.com or intel.com and restart.",
        "Check that the computer is not too hot (see D4)."]),
    p("S8", "The computer goes to sleep", "There are gaps in the recordings, often at night. Health warns about sleep.", [
        "Open Windows Settings, System, Power. Set sleep to Never when plugged in.",
        "On a laptop, also set closing the lid to Do nothing.",
        "The screen itself may turn off. That is fine."],
      "Use a computer that does nothing else."),
    p("S9", "Power cut", "Health says the computer runs on battery, or everything went dark.", [
        "Cameras, router and recorder also need power. A laptop alone does not help.",
        "When power returns, check that the router is on first, then the cameras, then Arivien.",
        "In the computer's BIOS, set Restore on AC power loss to On, so a desktop PC starts by itself.",
        "Check the clock (S11) and look at Recordings for the gap."],
      "Put the computer, router and camera switch on a UPS. Turn on Start with Windows. Turn on the daily message: if it does not arrive, something is off."),
    p("S10", "Windows restarted for an update", "Arivien is closed in the morning.", [
        "Double-click start.bat.",
        "Turn on Start with Windows in Settings. Windows must also sign in after a restart.",
        "In Windows Update, set active hours or pause updates before an important weekend."]),
    p("S11", "The clock is wrong", "Alerts and videos show the wrong time. Phone messages or camera logins may fail.", [
        "Open Windows Settings, Time and language, Date and time. Turn on Set time automatically and press Sync now.",
        "Set the same time in the cameras and the recorder."],
      "Videos with a wrong time are weak evidence. Check the clock every month."),
    p("S12", "Windows or the antivirus blocks a file", "A blue Windows protected your PC window, or files disappear after installing.", [
        "Only continue if you downloaded Arivien from the official GitHub page.",
        "For the blue window, choose More info, then Run anyway.",
        "If the antivirus removed a file, restore it, allow the arivien-webcam folder, then run install.bat again.",
        "On a company computer, ask IT. Do not switch the antivirus off."]),
    p("S13", "Moving to another computer", "Cameras say their address cannot be read, or people and doors are missing.", [
        "Install Arivien on the new computer.",
        "Add the cameras, doors, phone and people again. Passwords and faces are locked to the old Windows account on purpose, so a copied folder is useless to a thief.",
        "Copy the recordings folder if you need the old videos.",
        "Delete the arivien-webcam folder on the old computer."]),
    p("S14", "The memory is almost full", "Everything on the computer is slow, and pictures arrive late.", [
        "Close browser tabs and programs you do not need.",
        "Restart the computer if it has been on for weeks.",
        "Arivien needs about 4 GB for itself. A computer with 16 GB is comfortable when it does nothing else."]),
    # ------------------------------------------------------------ C
    p("C1", "The camera does not answer", "No picture. Health says it does not answer at this address.", [
        "Check that the camera has power. Most show a small light, or glow red in the dark.",
        "Check the network cable at both ends, or the Wi-Fi signal.",
        "Unplug the camera for ten seconds and plug it in again. Wait two minutes.",
        "Its address may have changed. Press Add camera, Find cameras, and compare the address.",
        "The computer and camera must be on the same network. Guest Wi-Fi does not work.",
        "If several cameras failed together, check the switch, the recorder or the router."],
      "In the router, give every camera a fixed address (DHCP reservation)."),
    p("C2", "The camera refuses the password", "Health says the user name or password was refused.", [
        "Stop trying. Many cameras lock for 30 minutes after a few wrong attempts. Arivien waits ten minutes between attempts for this reason.",
        "Test the same user name and password in the camera's own app or web page.",
        "Use the camera's own password, not the one for its cloud account. On Tapo, create a Camera Account in the app under Advanced settings.",
        "On Hikvision, ONVIF needs its own user: Network, Advanced, Integration protocol.",
        "Remove the camera in Arivien and add it again with the right password."],
      "Make a separate user for Arivien with viewing rights only."),
    p("C3", "The camera answers but shows no video", "The address of the video is wrong.", [
        "Remove the camera and add it again. Choose Not sure as the make, so every known address is tried.",
        "On a recorder, check the channel number.",
        "Search the web for your model and the word RTSP, then use Enter the video address."]),
    p("C4", "The camera's video service is off", "The device answers, but not with video.", [
        "Open the camera's app or web page and turn on RTSP. Turn on ONVIF too if it is there.",
        "Tapo: create a Camera Account. EZVIZ: turn on LAN Live View or RTSP. Reolink: Settings, Network, Advanced, Port, then turn on RTSP.",
        "Check that the video port is 554. If not, write it after the address, for example 192.168.1.64:8554."]),
    p("C5", "The webcam is not available", "The webcam shows no picture.", [
        "Close Teams, Zoom, WhatsApp, the Camera app and browser tabs that use the webcam.",
        "Check the slider or key that covers the webcam.",
        "Open Windows Settings, Privacy and security, Camera. Allow desktop apps to use the camera.",
        "Unplug a USB webcam and use another socket directly on the computer."]),
    p("C6", "The camera has too many viewers", "The picture comes and goes, or the camera says it is busy.", [
        "Close other apps and tablets that show this camera.",
        "Choose the Smooth picture instead of Sharp.",
        "Connect through the recorder instead of the camera. Recorders allow more viewers."]),
    p("C7", "The picture freezes or keeps dropping", "Live shows Reconnecting again and again.", [
        "For Wi-Fi cameras, move the router closer, add a repeater or use a cable.",
        "Choose the Smooth picture.",
        "Set the camera to H.264, 10 to 15 pictures a second.",
        "For power over Ethernet, check that the cable is shorter than 100 metres and that the switch has enough power for all cameras.",
        "Try another cable. Damaged outdoor cables and plugs are the most common cause."]),
    p("C8", "The picture is dark, white, blurred or foggy", "People are missed at night or at certain hours.", [
        "Clean the lens and its cover with a soft cloth. Spider webs glow at night and cause false alarms.",
        "Turn the camera away from lamps, windows and the low sun. Turn on WDR in the camera's settings.",
        "At night, check that the infrared light works, and that no wall or gutter close by reflects it.",
        "Add a lamp. More light helps more than any setting.",
        "Condensation inside the cover means the seal is broken. Replace the camera or its seal."]),
    p("C9", "Find cameras does not list the camera", "The camera works in its own app but is not found.", [
        "Use the same network as the camera. Cameras behind a recorder often have a separate network, so add the recorder.",
        "Turn on ONVIF in the camera.",
        "Take the address from the camera's app or the router's list of devices and choose Enter an address.",
        "Company networks often keep cameras apart (VLAN). Ask IT to let this computer reach them."]),
    p("C10", "Battery and cloud-only cameras", "Ring, Blink, Arlo, Google Nest and other battery cameras offer no video address.", [
        "Install Home Assistant and add the camera there. Then use Add camera, Home Assistant.",
        "Expect delays. Battery cameras sleep to save power, so they are not suitable for guarded areas.",
        "For places that matter, use a wired camera with ONVIF or RTSP."]),
    p("C11", "One channel of the recorder stays black", "Other channels of the same recorder work.", [
        "Check that channel on the recorder's own screen. If it is black there too, the camera or its cable is the cause.",
        "Give the Arivien user the right to view that channel.",
        "Turn on the sub stream for that channel, or choose Sharp."]),
    p("C12", "No free place for another camera", "Arivien takes 16 cameras on one computer.", [
        "Remove cameras you do not need, or leave out channels without an area.",
        "Use a second computer for the other cameras.",
        "Watch the checks a second in Health. Under 3, the computer has too many cameras (see D3)."]),
    p("C13", "A camera was moved, covered or painted", "Its areas no longer fit, or the picture shows the wrong place.", [
        "Look at the last recording before the change to see who was there.",
        "Put the camera back, open it in Arivien and draw the area again.",
        "Walk through the area once to test it."],
      "Mount cameras at 2.5 to 3 metres and let another camera see them."),
    # ------------------------------------------------------------ D
    p("D1", "Detection has stopped", "Health shows detection in red. Nothing is being watched.", [
        "Wait 30 seconds. Arivien starts the model again by itself.",
        "Close both Arivien windows and double-click start.bat.",
        "Restart the computer. This clears a hung graphics card.",
        "Update the graphics driver.",
        "Until it is fixed, have someone watch the critical places."]),
    p("D2", "Detection fails on one camera", "One camera shows a warning, the others are fine.", [
        "Open the camera. If the picture is torn or grey, treat it as C7.",
        "Switch between Smooth and Sharp by adding it again.",
        "Set the camera to H.264 instead of H.265."]),
    p("D3", "Detection is slow", "Health shows few checks a second. Fast people may be missed.", [
        "Close games, video editing and other programs that use the graphics card.",
        "Plug in the laptop. On battery it runs much slower.",
        "Choose Smooth pictures and remove cameras you do not need.",
        "Health shows whether the graphics card is used. Without one, expect about 2 checks a second for all cameras together.",
        "Areas need at least 3 checks a second."]),
    p("D4", "The computer is hot or loud", "The fan runs all the time and detection gets slower.", [
        "Place the computer where air can move, never in a closed cupboard.",
        "Clean the air openings.",
        "Remove cameras you do not need.",
        "In a hot workshop, use an industrial PC or put the computer in a cooler room."]),
    p("D5", "People are missed", "Someone walked by and was not detected.", [
        "Check how large the person is in the picture. Under about one twentieth of the picture height is too small. Move the camera closer or choose Sharp.",
        "Check for an ignored area that covers the place.",
        "Avoid steep views from the ceiling. The AI knows people from the side better than from above.",
        "Check light and lens (C8) and speed (D3).",
        "Full protective suits, lying people and people behind machines are harder to detect. Test this in your place."]),
    p("D6", "It sees people who are not there", "Posters, mannequins, mirrors, a coat on a chair or a TV count as a person.", [
        "Open the camera and use Ignore an area for the poster, TV or mirror.",
        "Click the area and set Alert after to 5 seconds.",
        "Draw the area smaller, on the floor where people really stand."]),
    p("D7", "A pet or object gets the wrong name", "The parrot is called bird, or the cat gets another cat's name.", [
        "Open Pets and objects and teach it 5 to 10 clear pictures from different angles.",
        "Forget a wrong name and teach it again.",
        "Two pets that look alike cannot be told apart reliably."]),
    p("D8", "Helmets, masks, gloves or fire are not detected", "You expected an alert for missing safety gear or smoke.", [
        "This version does not do that. It detects people, animals, vehicles and common objects.",
        "Never use Arivien as a smoke detector or a machine safety stop. Use certified equipment for that."]),
    p("D9", "Forklifts or ambulances are not found", "A forklift drives past and nothing is counted, or Health says the forklift model is missing.", [
        "If Health says the model is missing, run install.bat again. It downloads about 310 MB.",
        "Test with your own forklift. Yellow or orange counterbalance trucks in good light work best. Dark or half hidden ones, reach trucks and pallet jacks are often missed.",
        "The forklift should fill at least a tenth of the picture height. Arivien looks about once a second, so one that crosses in under two seconds can be missed.",
        "Small tractors and loaders can be taken for a forklift.",
        "Ambulances count as vehicles. The word possible ambulance is a guess from the picture: fire engines and white vans can look alike. Never let anything important depend on it."],
      "Do not use Arivien to prevent collisions. Use certified equipment for that."),
    # ------------------------------------------------------------ A
    p("A1", "Someone was in the area and there was no alert", "The most important problem to solve. The camera's page says why under Areas.", [
        "Is the area on, and set to Alert? An area set to Count raises no alarm.",
        "Is the person known and allowed there? Then no alert is correct. Test with someone unknown, or change where that person may be.",
        "Is the area large enough? Draw it on the floor, where feet stand, and wider than a person.",
        "Look at Alert after: 30 seconds means nothing happens before that.",
        "Look at Active. Outside its hours an area raises no alerts.",
        "Check Health: the engine and detection must be green.",
        "Was the person seen at all? If there was no box around them, go to D5."],
      "Walk through every guarded area once a week and check that the alert and the phone message arrive."),
    p("A2", "Too many alerts", "People stop looking at them, which is dangerous.", [
        "Draw the area tighter. Leave out paths where people may walk.",
        "Set Alert after to 5 or 15 seconds.",
        "Set Active to certain hours, for example only at night.",
        "Set It counts as inside when to Feet, so that someone leaning over the line does not count.",
        "Name the people who work there and allow them in that area.",
        "Untick Animals in the area, if a cat visits.",
        "Use Ignore an area for doors with glass, screens and roads."]),
    p("A3", "The alert does not go away", "The red bar stays although nobody is there.", [
        "Press Acknowledge. The sound stops and the alert stays in the list.",
        "Open the camera. A box on an empty place means a wrong detection (D6).",
        "If the camera is offline, fix that first (C1)."]),
    p("A4", "There is no sound", "The red bar appears silently.", [
        "Turn on the alarm sound with the bell at the top. Browsers block sound until you click once after opening the page.",
        "Check the volume and the chosen speaker in Windows.",
        "Keep the page open. A closed page makes no sound, but phone messages still arrive."]),
    p("A5", "The count of people or vehicles is wrong", "The Areas screen shows more or fewer entries than there were.", [
        "Draw the area on the floor, large enough that people take two or three steps in it. A thin line is easy to miss.",
        "Choose Feet or wheels. Then people who only pass in front of the area do not count.",
        "At a door, switch on Only count those who come in from outside the area. People leaving are then not counted.",
        "People who are hidden behind others for more than 3 seconds can be counted twice. Hang the camera higher.",
        "One person who leaves and comes back counts again. This is an entry count, not a number of different people.",
        "Compare with a count by hand for 15 minutes before you rely on the numbers."]),
    # ------------------------------------------------------------ N
    p("N1", "The message service cannot be reached", "Health shows the phone in red. Messages wait and are sent later.", [
        "Check the internet connection of the computer.",
        "On a company network, ask IT to allow ntfy.sh or api.telegram.org.",
        "Messages are kept for two hours and then sent with the original time.",
        "The red bar and the sound on the computer work without internet."],
      "For important places, add a mobile router as a second connection."),
    p("N2", "The message service has a fault", "Health shows an error number starting with 5.", [
        "Wait. The service is having trouble and Arivien keeps trying.",
        "If it lasts longer than an hour, connect the phone through the other way (ntfy or Telegram)."]),
    p("N3", "The message service refuses", "Health says refused. Messages do not arrive.", [
        "Telegram: the bot was deleted, blocked or got a new token. Connect the phone again in Settings.",
        "ntfy: connect the phone again and scan the new code."]),
    p("N4", "Too many messages or pictures too large", "The free ntfy.sh service allows 250 messages a day.", [
        "Reduce alerts (A2).",
        "Switch off People or pictures under Phone.",
        "Use Telegram, or your own ntfy server, for large sites."]),
    p("N5", "The phone stays silent", "Send a test says sent, but the phone shows nothing.", [
        "Is the phone subscribed to exactly the channel shown in Settings? Scan the code again.",
        "Allow notifications for ntfy or Telegram in the phone's settings.",
        "Switch off battery saving for the app. Xiaomi, Oppo, Vivo, Samsung and OnePlus often stop apps in the background: allow autostart and set battery to Unrestricted.",
        "On Android, turn on Instant delivery in the ntfy app.",
        "Allow the app in Do not disturb, or you will miss alerts at night."]),
    p("N6", "A phone was lost, or an employee left", "Someone else may read the messages or press Unlock.", [
        "At once: open Settings, Phone, and press Disconnect. Old codes stop working.",
        "Connect again. Everybody who should get messages scans the new code.",
        "Check the door log on the Doors screen."],
      "Lock every phone with a PIN and hide notification content on the lock screen."),
    p("N7", "Messages arrive late", "They arrive minutes after the event.", [
        "A message that says sent late means the internet was down (N1).",
        "Otherwise the phone is saving power (N5)."]),
    p("N8", "No phone is connected", "Nobody is told when the page is closed.", [
        "Open Settings, Phone, Connect a phone.",
        "Install the free ntfy app, scan the code, and press Send a test."]),
    # ------------------------------------------------------------ P
    p("P1", "A known person is shown as unknown", "Their name does not appear, or they set off an alert.", [
        "Wait three seconds with the face towards the camera.",
        "The face must be at least 30 dots wide in the picture. Choose Sharp or move the camera closer.",
        "Add 3 to 5 new pictures taken with this camera: Edit on the People screen.",
        "Masks, helmets, sunglasses and steep angles hide the face. Place the camera at face height near the entrance.",
        "Give visitors and masked staff a badge or a person who checks. Do not rely on faces in clean rooms."]),
    p("P2", "Someone is mistaken for another person", "Serious: a stranger could count as allowed.", [
        "Write down the time and look at the video.",
        "Delete that person on the People screen and add them again with new, clear pictures.",
        "Twins and close family can look the same to the AI. Do not give either of them automatic trust.",
        "Tell your technician. Until it is solved, remove the person's allowed places."]),
    p("P3", "Nobody is recognised", "Everyone is only called Person.", [
        "Check Settings: in a public place nobody is recognised, on purpose.",
        "Open the camera and switch on Recognise people.",
        "If Health says the face models are missing, run install.bat again."]),
    p("P4", "The same visitor has several IDs", "Visitor 4 and Visitor 9 are the same person.", [
        "Name one of them and delete the other.",
        "Add a few pictures so that later visits match."]),
    p("P5", "The time report looks wrong", "Times are too short or a phone was counted by mistake.", [
        "It counts only time in front of a camera with the face recognised. Someone in another room or facing away is not counted.",
        "A calculator, scanner or wallet can look like a phone.",
        "Never use it alone for pay, warnings or dismissal. Talk to the person."]),
    # ------------------------------------------------------------ L
    p("L1", "The lock does not answer", "The Doors screen shows it in red.", [
        "Use the key or the handle. Never depend on Arivien to get in or out.",
        "Check the lock's battery or power and its Wi-Fi.",
        "Check that its address has not changed, and give it a fixed address in the router.",
        "With Home Assistant, open it and see whether it still controls the lock."]),
    p("L2", "The lock refuses the login", "User name, password or access token was refused.", [
        "Test the login in the lock's own app or web page.",
        "Home Assistant: create a new long-lived access token in your profile, Security.",
        "Edit the door and enter the new one."]),
    p("L3", "The lock refuses to open", "The login works, but the lock says no.", [
        "Allow remote opening for this user in the lock's or door station's settings.",
        "Some locks need a code. Enter it when you edit the door.",
        "Check the door number on stations with two doors."]),
    p("L4", "The door's settings cannot be read", "This happens after moving to another computer or Windows account.", [
        "Edit the door and enter the address and password again."]),
    p("L5", "It says unlocked, but the door stays shut", "Arivien and the lock agree, the door does not move.", [
        "Listen for a click. With a click, the door is jammed: check the hinges and the strike plate.",
        "Without a click, check the wiring between relay and lock, and the lock's power supply.",
        "Raise the opening time to 8 or 10 seconds for a slow person or a heavy door."]),
    p("L6", "There is no Unlock button on the phone", "The message arrives without a button.", [
        "Turn on Unlock from the phone in Settings, Phone.",
        "The button works for two minutes. After that, use the Doors screen on the computer.",
        "On an iPhone, press and hold the message to see the button.",
        "The person must be chosen for that door, and the camera must be linked to it."]),
    p("L7", "A door was opened and nobody knows why", "Treat this as a security incident.", [
        "Go to the door or send someone. Call the police if you suspect a break-in.",
        "Open the Doors screen. The log shows the time, the person and whether it was the screen or the phone.",
        "If Arivien did not open it, check the lock's own app for other users.",
        "Disconnect the phone (N6), then change the lock's password.",
        "Keep the video: press Keep in Recordings."]),
    p("L8", "Fire or emergency", "People must always be able to leave.", [
        "Every door must open from inside without power, network, app or key.",
        "Magnetic locks must release on the fire alarm and on loss of power. A certified installer must do this.",
        "Never put a lock controlled by Arivien on the only emergency exit."]),
    # ------------------------------------------------------------ R
    p("R1", "The disk is almost full", "Health warns about space. Under about 1 GB, new videos are no longer saved.", [
        "Lower the limit in Settings, Storage. The oldest videos are deleted.",
        "Empty the Recycle Bin and the Downloads folder.",
        "Choose Alerts only instead of Non-stop.",
        "Fit a larger disk. Non-stop recording used 6 to 9 GB a day for one 1280 × 720 camera in our test. Larger or busier pictures need more."]),
    p("R2", "An alert has no video", "The alert is in the list, but there is no Watch button.", [
        "Wait ten seconds after the alert ends.",
        "Open the camera and check Record: it must not be Nothing.",
        "Check the disk (R1).",
        "Old videos are deleted when the limit is reached. The alert stays."]),
    p("R3", "A part of the recording is missing", "There is a gap in the list.", [
        "Compare the time with Health and the phone messages: power cut (S9), sleep (S8) or camera offline (C1).",
        "With Alerts only, there are no videos between alerts. That is normal."],
      "For evidence that must never be missing, keep a normal CCTV recorder running next to Arivien."),
    p("R4", "The police or a court asks for a video", "You need a clean copy.", [
        "Press Keep at once, so the video is not deleted.",
        "Press Download. Do not cut or rename the file.",
        "Write down the camera, date, time, who made the copy, and how far the clock was off.",
        "Ask for the request in writing and note who received the copy."]),
    p("R5", "A video does not play", "The player stays black.", [
        "Download it and open it with VLC.",
        "A video from the moment of a power cut can be damaged. Look at the one before.",
        "Use a current version of Chrome or Edge."]),
    p("R6", "The AI description is missing or wrong", "No text under an alert, or it is nonsense.", [
        "The text is a help, not evidence. Look at the picture.",
        "It needs up to a minute after starting.",
        "If Health says the describing model is not running, restart Arivien. Alerts work without it."]),
    # ------------------------------------------------------------ X
    p("X1", "The computer was stolen", "Videos, faces and passwords were on it.", [
        "Change the passwords of all cameras, the recorder and the locks.",
        "Disconnect the phone channel: delete the subscription in ntfy, or the bot in Telegram.",
        "Camera passwords and faces are encrypted for your Windows account. Videos and pictures are not, unless BitLocker is on.",
        "A loss of personal data may have to be reported to the authority within 72 hours. Ask a lawyer or your data protection officer."],
      "Turn on BitLocker, use a strong Windows password and lock the computer in a cabinet with air flow."),
    p("X2", "Someone does not want to be recognised", "An employee, guest or neighbour objects.", [
        "Press Delete on the People screen. Face, times and history are removed at once.",
        "Switch off Recognise people on that camera, or choose Public place.",
        "Agreement must be free. Offer another way in, such as a key or a badge."]),
    p("X3", "Someone asks which data you have about them", "In many countries they have a right to know.", [
        "Look at People, Time report, Alerts and Recordings for that person.",
        "Give them a copy without showing other people, or explain why you cannot.",
        "Answer in time. In the European Union the limit is one month."]),
    p("X4", "The camera sees too much", "It shows a neighbour's garden, a street, a toilet or a changing room.", [
        "Turn the camera or cover that part inside the camera's own settings (privacy mask). Ignore an area only stops detection. It still records.",
        "Never film toilets, changing rooms, prayer rooms or medical rooms.",
        "Put up a sign that says who films, why, and whom to call."]),
    p("X5", "Someone wants to watch from outside", "You want to open the live picture on your phone or at home.", [
        "This version shows the live picture only on its own computer. Phone messages work everywhere.",
        "Never open port 8090 or 8080 in the router. There is no login, so anyone could watch.",
        "Use the camera's own app until Arivien has logins."]),
]
BY_CODE = {x["code"]: x for x in PROBLEMS}

# What goes wrong in each kind of place, and how to set it up to avoid it.
PLACES = [
    ("Home", "Choose Home", [
        "Put one camera at face height near the entrance, looking at people as they arrive.",
        "Name everyone who lives there, then teach your pets under Pets and objects.",
        "Pets get a name, but they do not trigger the Unlock question. A stranger could follow a dog in."],
     [("The postman sets off an alert every day", "A2"), ("Grandma is not recognised with new glasses", "P1"),
      ("The cat triggers the alarm at night", "A2"), ("Children hold a photo up to the camera", "P2"),
      ("The router was restarted and cameras are gone", "C1"), ("The phone was lost", "N6")]),
    ("Small shop", "Choose Workplace", [
        "Use the setups Staff area and Cash counter, and Entrance to count visitors.",
        "Allow the staff on the People screen. Add an area for the shop floor that is active from closing to opening.",
        "Put the computer and router on a UPS."],
     [("Power cut in the evening", "S9"), ("Reflections in the shop window", "D6"), ("The sun shines into the lens", "C8"),
      ("The disk is full after a week", "R1"), ("The police want a video of a theft", "R4"), ("No sound at the till", "A4")]),
    ("Mall and public place", "Choose Public place", [
        "Nobody is recognised and no face data is kept. Areas still count and raise alerts.",
        "Use it for service corridors, plant rooms, roof doors and closed shops at night.",
        "Plan one computer for up to 16 cameras, fewer if it is slow. Test with your own cameras first."],
     [("Crowds: some people are hidden behind others", "D5"), ("Mannequins and large posters", "D6"),
      ("Cleaners at night set off alerts", "A2"), ("Cameras are on a separate network", "C9"),
      ("Too many cameras for one computer", "C12"), ("A visitor asks for their picture to be deleted", "X3")]),
    ("Office", "Choose Workplace", [
        "Tell staff in writing before switching on recognition or the time report. Many countries require more than that.",
        "Use the setups Server room, Office after hours and Reception.",
        "The time report shows time on camera, not work. Do not judge people by it."],
     [("An employee objects", "X2"), ("IT blocks the messages", "N1"), ("Someone left the company", "N6"),
      ("The computer sleeps at night", "S8"), ("A glass wall shows people from the next room", "D6"), ("Two people look alike", "P2")]),
    ("Factory and warehouse", "Choose Workplace", [
        "Put the computer in a cool, dust-free room, not on the shop floor.",
        "Use wired cameras in protective housings and clean the lenses every week.",
        "Arivien does not replace light curtains, emergency stops or any other certified safety device."],
     [("Dust, steam or oil on the lens", "C8"), ("Vibration moved the camera", "C13"), ("Helmets and masks hide faces", "P1"),
      ("Forklifts are missed", "D9"), ("Cable longer than 100 metres", "C7"), ("Heat in the control cabinet", "D4")]),
    ("Hospital and clinic", "Choose Workplace, or Public place where patients are seen", [
        "Never point a camera at treatment, changing or patient rooms. Ask your data protection officer before you start.",
        "Use the setups Emergency entrance, Medicine or equipment room, Corridor section and Ambulance entrance.",
        "Arivien is not a medical device and not a patient alarm. It must never be the only thing that calls for help."],
     [("Ambulances are not named", "D9"), ("Visitors in the corridor set off alerts", "A2"), ("Masks hide faces", "P1"),
      ("The number of visitors looks wrong", "A5"), ("A patient asks for their pictures", "X3"), ("Mirrors and glass doors", "D6")]),
    ("Pharmacy and clean rooms", "Choose Workplace", [
        "Full suits hide faces. Control entry with badges and use Arivien to notice people in the wrong room.",
        "Arivien is not a validated system for GMP records. Check with your quality department before using it in a regulated process.",
        "Use smooth, sealed camera housings that can be disinfected."],
     [("Suited staff are shown as unknown", "P1"), ("Disinfectant leaves a film on the lens", "C8"), ("Glass walls and mirrors", "D6"),
      ("A gap in the recording during an audit", "R3"), ("The clock differs from other systems", "S11"), ("Someone enters outside working hours", "A1")]),
]
