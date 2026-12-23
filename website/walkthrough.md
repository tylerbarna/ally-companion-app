---
title: Set it up step by step
hide: [toc]
---

# Set it up step by step

<div id="guide">

<div id="choose" class="step">
<p>This guide shows one step at a time. You can stop and come back later, because this browser remembers your place. Allow about 20 minutes.</p>
<h2 tabindex="-1">What do you want to use it on?</h2>
<div class="choices">
<button type="button" data-path="windows"><strong>My Windows PC</strong><span>Look after the handheld from a desktop or laptop.</span></button>
<button type="button" data-path="mac"><strong>My Mac</strong><span>Look after the handheld from a Mac.</span></button>
<button type="button" data-path="handheld"><strong>Only the handheld</strong><span>The shortest way. You need no other computer.</span></button>
</div>
<p>Not sure? If you have a computer, choose it. A full screen and keyboard make everything easier, and the handheld gets its own copy too. The app doesn't run on a phone, but you can read along on one.</p>
</div>

<div id="progress" hidden>
<span id="count" aria-live="polite"></span>
<progress id="bar" value="1" max="1" aria-label="Progress"></progress>
<button id="change" type="button">Change setup</button>
</div>

<section class="step" data-paths="windows mac">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Get your handheld ready</h2>
<ol>
<li>Plug in the charger and turn the handheld on.</li>
<li>If it starts in the full-screen Xbox view, hold the Xbox button and choose <strong>Windows Desktop</strong>.</li>
<li>Connect it to the <strong>same Wi-Fi</strong> as your computer. Use your home Wi-Fi, not a guest network.</li>
<li>Open <strong>Settings</strong>, <strong>Network &amp; internet</strong>, <strong>Wi-Fi</strong>, and then the properties of the network you're connected to.</li>
<li>Under <strong>Network profile type</strong>, choose <strong>Private network</strong>. This lets your own computer reach the handheld. On hotel or café Wi-Fi, keep it on Public.</li>
</ol>
<p class="see"><strong>You should see:</strong> Private network is selected for your home Wi-Fi.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>The keyboard doesn't appear on the handheld</dt><dd>Tap the keyboard icon near the clock, or press the Windows key + Ctrl + O.</dd>
<dt>I can't find Network profile type</dt><dd>Choose <strong>Wi-Fi</strong>, then the line with your network's name followed by "properties". It's near the top of that page.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows handheld">
<p class="where" data-device>On the Windows device you chose</p>
<h2 tabindex="-1">Install Ally Companion</h2>
<p data-only="handheld">Open this page in the browser <strong>on the handheld</strong> and download the app there.</p>
<p><a class="md-button md-button--primary" href="https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe">Download for Windows</a></p>
<ol>
<li>Open <strong>Ally-Companion-Setup</strong> from your <strong>Downloads</strong> folder.</li>
<li>Windows will probably show a blue box saying <strong>Windows protected your PC</strong>. Choose <strong>More info</strong>, then <strong>Run anyway</strong>.</li>
<li>If it asks who to install it for, choose <strong>Install for me only</strong>. The app can then update itself.</li>
<li>Keep choosing <strong>Next</strong>, then <strong>Install</strong>. Leave the last box ticked and choose <strong>Finish</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> Ally Companion opens and shows the <strong>Setup Wizard</strong>.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Why does Windows warn me?</dt><dd>It warns about every app whose maker hasn't paid for a certificate. This app is free and has none yet. The warning says nothing about what is in the file, so only go on with the file from this page.</dd>
<dt>The browser says the file isn't commonly downloaded</dt><dd>Open the <strong>⋯</strong> menu next to the download and choose <strong>Keep</strong>.</dd>
<dt>There's no "Run anyway"</dt><dd>Some newer PCs use <strong>Smart App Control</strong>, which blocks every app without a certificate. Don't turn that protection off for this. Use another device instead. On a work or school computer, someone else may have blocked it.</dd>
<dt data-only="handheld">I only see the full-screen Xbox view</dt><dd data-only="handheld">Hold the Xbox button, then choose <strong>Windows Desktop</strong>.</dd>
<dt data-only="handheld">The keyboard doesn't appear</dt><dd data-only="handheld">Tap the keyboard icon near the clock, or press the Windows key + Ctrl + O.</dd>
<dt>Ally Companion didn't open</dt><dd>Open <strong>Ally Companion</strong> from the Start menu.</dd>
</dl></details>
</section>

<section class="step" data-paths="mac">
<p class="where">On your Mac</p>
<h2 tabindex="-1">Install Python</h2>
<p>Python is the free software Ally Companion runs on. The version that comes with macOS is too old.</p>
<ol>
<li>Open <a href="https://www.python.org/downloads/">python.org/downloads</a> and choose the big <strong>Download Python</strong> button.</li>
<li>Open the downloaded file and follow the installer. The normal choices are fine.</li>
</ol>
<p class="see"><strong>You should see:</strong> "The installation was successful." You can close the installer.</p>
<details><summary>Something went wrong?</summary>
<dl><dt>I may already have Python</dt><dd>Installing it again this way does no harm.</dd></dl></details>
</section>

<section class="step" data-paths="mac">
<p class="where">On your Mac</p>
<h2 tabindex="-1">Download Ally Companion</h2>
<p><a class="md-button md-button--primary" href="https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-macOS.app.zip">Download for Mac</a></p>
<ol>
<li>Open your <strong>Downloads</strong> folder. If you only see <strong>Ally-Companion-macOS.app.zip</strong>, double-click it.</li>
<li>Drag <strong>Ally Companion</strong> onto <strong>Applications</strong> in the list on the left.</li>
</ol>
<p class="see"><strong>You should see:</strong> Ally Companion in your Applications folder.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>I don't see Applications on the left</dt><dd>In Finder, choose <strong>Go</strong> and then <strong>Applications</strong> at the top of the screen, and drag the app into that window.</dd>
<dt>It says the app is already there</dt><dd>Close Ally Companion if it's open, then choose <strong>Replace</strong>. Your settings stay.</dd>
</dl></details>
</section>

<section class="step" data-paths="mac">
<p class="where">On your Mac</p>
<h2 tabindex="-1">Open Ally Companion</h2>
<ol>
<li>Double-click <strong>Ally Companion</strong> in your <strong>Applications</strong> folder. Your Mac will refuse the first time. Choose <strong>Done</strong>, not Move to Trash.</li>
<li>Open <strong>System Settings</strong>, then <strong>Privacy &amp; Security</strong>, and scroll down to the message about Ally Companion. Choose <strong>Open Anyway</strong> and confirm.</li>
<li>The app asks to download a few parts. Choose <strong>Download</strong>. It usually takes less than a minute.</li>
<li>If your Mac asks to find devices on your local network, choose <strong>Allow</strong>. Ally Companion needs this to reach the handheld.</li>
</ol>
<p class="see"><strong>You should see:</strong> a window titled <strong>Setup Wizard</strong>. If it doesn't open by itself, choose <strong>Setup Wizard</strong> at the top.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Why does my Mac refuse?</dt><dd>It does this for every app whose maker hasn't paid for a certificate. This app is free and has none yet. The message says nothing about what is in the file, so only go on with the file from this page.</dd>
<dt>There's no "Open Anyway" button</dt><dd>It only appears for about an hour after your Mac blocks the app. Open <strong>Ally Companion</strong> again, choose <strong>Done</strong>, then look again. On macOS 14 or older, hold Control, click the app, choose <strong>Open</strong>, then <strong>Open</strong> again.</dd>
<dt>It asks for Python</dt><dd>Go back to the step <strong>Install Python</strong>, then open the app again.</dd>
<dt>The parts could not be downloaded</dt><dd>Check your internet connection, close the app and open it again.</dd>
<dt>I chose Don't Allow by mistake</dt><dd>Open <strong>System Settings</strong>, <strong>Privacy &amp; Security</strong>, <strong>Local Network</strong>, and turn on Ally Companion.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Open the pairing file</h2>
<p>Open this page in the browser <strong>on the handheld</strong>, or go to <strong>github.com/tylerbarna/ally-companion-app/releases/latest</strong> there.</p>
<p><a class="md-button md-button--primary" href="https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Pair-This-Handheld.zip">Download Pair-This-Handheld.zip</a></p>
<ol>
<li>Press and hold the file (or right-click it), choose <strong>Extract All...</strong>, then <strong>Extract</strong>.</li>
<li>In the folder that opens, double-click <strong>1-Double-Click-To-Pair-Handheld</strong>.</li>
<li>When Windows asks for permission, choose <strong>Yes</strong>.</li>
<li>Wait. The first time, Windows may need several minutes to download what it needs.</li>
</ol>
<p class="see"><strong>You should see:</strong> a <strong>Handheld address</strong> and a <strong>PIN</strong>. Leave that window open.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Windows shows a blue box saying "Windows protected your PC"</dt><dd>Choose <strong>More info</strong>, then <strong>Run anyway</strong>. Only do it for the file from this page.</dd>
<dt>It says to extract the zip first</dt><dd>You opened the file from inside the zip. Go back and use <strong>Extract All...</strong></dd>
<dt>It says my network is Public</dt><dd>If this is your own network at home, type <strong>yes</strong> and press Enter. The file then makes it a Private network. On any other network, such as in a hotel, close the window.</dd>
<dt>The PIN has run out</dt><dd>It works for 5 minutes. Press Enter in that window for a new one.</dd>
<dt>The handheld has no internet</dt><dd>In the Setup Wizard on your computer, open <strong>Use a USB drive</strong> and follow the steps there.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac">
<p class="where" data-device>On your computer</p>
<h2 tabindex="-1">Connect the two</h2>
<ol>
<li>In the <strong>Setup Wizard</strong>, leave the first choice selected and choose <strong>Next Step</strong>.</li>
<li>Type the <strong>Handheld address</strong> and the <strong>PIN</strong> from the handheld's screen, and choose <strong>Connect</strong>.</li>
<li>Both screens now show a code. If they're <strong>exactly the same</strong>, choose <strong>Codes Match</strong> here.</li>
<li>On the handheld, type <strong>yes</strong> and press Enter. Choose <strong>Yes</strong> when Windows asks once more, and wait.</li>
</ol>
<p class="see"><strong>You should see:</strong> <strong>Paired with</strong> and your handheld's name. Choose <strong>Next Step</strong>.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>The codes are different</dt><dd>Choose <strong>Cancel Pairing</strong> on the computer and press Enter on the handheld. Something else answered. Make sure that you typed the address from the handheld's own screen, and try again.</dd>
<dt>Nothing answered</dt><dd>Check these in order: the pairing window on the handheld is still open, both devices are on the same Wi-Fi and not on a guest network, the handheld's Wi-Fi is set to <strong>Private network</strong>, and VPNs are off on both.</dd>
<dt>It asks me to type REPLACE</dt><dd>This handheld already has its own remote access settings. If you didn't set those up, ask whoever did. Typing REPLACE keeps a copy of the old settings and then replaces them. Pressing Enter stops without changing anything.</dd>
</dl></details>
</section>

<section class="step" data-paths="handheld">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Choose "Right on This Windows Handheld"</h2>
<ol>
<li>In the <strong>Setup Wizard</strong>, choose <strong>Right on This Windows Handheld</strong>. Nothing on your network can connect to the handheld this way.</li>
<li>Choose <strong>Next Step</strong> and wait for the test to finish.</li>
<li>Choose <strong>Next Step</strong> again.</li>
</ol>
<p class="see"><strong>You should see:</strong> <strong>Back up your saves</strong>.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>The Setup Wizard isn't showing</dt><dd>Choose <strong>Setup Wizard</strong> at the top of Ally Companion.</dd>
<dt>It says "Not connected yet"</dt><dd>Choose <strong>Try Again</strong>. If it fails again, close Ally Companion and open it once more.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac handheld">
<p class="where" data-device>In Ally Companion</p>
<h2 tabindex="-1">Back up your game saves</h2>
<p>You can skip this, but it's worth doing before you change anything else.</p>
<ol>
<li>Choose <strong>Find My Saves</strong>. The <strong>Saves</strong> page opens.</li>
<li>If it offers to install <strong>Ludusavi</strong>, choose that. It's a free tool that finds saves for thousands of games.</li>
<li>Tick the games you want, then choose <strong>Back Up</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> your new backup in the list on the Saves page.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Some games are missing</dt><dd>Not every game can be found automatically. Games with Steam Cloud also keep their own online copy.</dd>
<dt>I want to skip this</dt><dd>Choose <strong>Finish Setup</strong>. You can back up any time from the Saves page.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac handheld">
<p class="where">All done</p>
<h2 tabindex="-1">Ally Companion is ready</h2>
<ol>
<li data-only="windows mac">Wake the handheld and keep its screen on.</li>
<li data-only="windows handheld">Open <strong>Ally Companion</strong> from the Start menu.</li>
<li data-only="mac">Open <strong>Ally Companion</strong> with Command + Space.</li>
<li>When you're finished, close it. Nothing keeps running on this device, unless you turn on phone pairing.</li>
</ol>
<p>When there's a newer version, the app shows <strong>Update Ready</strong> at the top. Your settings and backups stay.</p>
<p><a class="md-button md-button--primary" href="../USING_ALLY_COMPANION/">See what you can do</a></p>
</section>

<div id="steps-nav" hidden>
<button id="back" type="button" class="md-button">Back</button>
<button id="next" type="button" class="md-button md-button--primary">I've done this</button>
</div>

</div>

<script src="../walkthrough.js"></script>

Looking for something special, such as running it without installing? See [all the setup details](GETTING_STARTED.md). If something doesn't work, see [Troubleshooting](TROUBLESHOOTING.md).
