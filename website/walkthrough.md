---
title: Set it up step by step
hide: [toc]
---

# Set it up step by step

<div id="guide">

<div id="choose" class="step">
<p>This guide shows one step at a time. You can stop and come back later, because this browser remembers your place. Allow about 20 minutes, or 30 with a Mac.</p>
<h2 tabindex="-1">What do you want to use it on?</h2>
<div class="choices">
<button type="button" data-path="windows"><strong>My Windows PC</strong><span>Look after the handheld from a desktop or laptop.</span></button>
<button type="button" data-path="mac"><strong>My Mac</strong><span>Look after the handheld from a Mac. Slightly harder to set up.</span></button>
<button type="button" data-path="handheld"><strong>Only the handheld</strong><span>The shortest way. You need no other computer.</span></button>
</div>
<p>Not sure? If you have a computer, choose it. A full screen and keyboard make everything easier, and the handheld gets its own copy too. The app doesn't run on a phone, but you can read along on one.</p>
</div>

<div id="progress" hidden>
<span id="count" aria-live="polite"></span>
<progress id="bar" value="1" max="1" aria-label="Progress"></progress>
<button id="change" type="button">Change setup</button>
</div>

<section class="step" data-paths="windows">
<p class="where">On your Windows PC</p>
<h2 tabindex="-1">Install Ally Companion</h2>
<p><a class="md-button md-button--primary" href="https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe">Download for Windows</a></p>
<ol>
<li>Open your <strong>Downloads</strong> folder and double-click <strong>Ally-Companion-Setup</strong>.</li>
<li>Windows will probably show a blue window that says <strong>Windows protected your PC</strong>. Click <strong>More info</strong>, then <strong>Run anyway</strong>.</li>
<li>The installer opens. Click <strong>Next</strong>, then <strong>Install</strong>.</li>
<li>At the end, leave the box ticked and click <strong>Finish</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> Ally Companion opens and asks <strong>Which device is this?</strong></p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Why does Windows warn me?</dt><dd>It warns about every app whose maker hasn't paid for a certificate. This app is free and has none yet. The warning says nothing about what is in the file, so only go on with the file from this page.</dd>
<dt>The browser says the file isn't commonly downloaded</dt><dd>In the list of downloads, open the <strong>⋯</strong> menu next to the file and choose <strong>Keep</strong>. If it asks again, choose <strong>Show more</strong>, then <strong>Keep anyway</strong>.</dd>
<dt>There's no "Run anyway"</dt><dd>Some newer PCs use <strong>Smart App Control</strong>, which blocks every app without a certificate. Don't turn that protection off for this. Use another computer instead. On a work or school computer, someone else may have blocked it.</dd>
<dt>Ally Companion didn't open</dt><dd>Open <strong>Ally Companion</strong> from the Start menu.</dd>
</dl></details>
</section>

<section class="step" data-paths="mac">
<p class="where">On your Mac</p>
<h2 tabindex="-1">Install Python</h2>
<p><strong>A Mac is slightly harder to set up than a Windows PC.</strong> You install one more free program, and your Mac has to be told once that it may open the app. The next three steps take you through it. The <a href="../SETUP_ON_A_MAC/">page for Macs</a> has every click.</p>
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
<p class="see"><strong>You should see:</strong> Ally Companion asks <strong>Which device is this?</strong></p>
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
<p class="where" data-device>On your computer</p>
<h2 tabindex="-1">Choose "This is my computer"</h2>
<ol>
<li>Ally Companion asks <strong>Which device is this?</strong> Click <strong>This is my computer</strong>.</li>
<li>Leave the window open. Your computer now looks for your handheld by itself.</li>
</ol>
<p class="see"><strong>You should see:</strong> "Looking for your handheld".</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>It doesn't ask me anything</dt><dd>Click <strong>Setup Wizard</strong> at the top of Ally Companion.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac handheld">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Get your handheld ready</h2>
<ol>
<li>Plug in the charger and turn the handheld on.</li>
<li>If it starts in the full-screen Xbox view, hold the <strong>Xbox button</strong> and choose <strong>Windows Desktop</strong>.</li>
<li>Tap the network icon near the clock and connect it to your home Wi-Fi.<span data-only="windows mac"> Use the <strong>same Wi-Fi</strong> as your computer, not a guest network.</span></li>
</ol>
<p class="see"><strong>You should see:</strong> the normal Windows desktop, and the handheld is online.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>The keyboard doesn't appear</dt><dd>Tap the keyboard icon near the clock, or press the Windows key + Ctrl + O.</dd>
<dt data-only="windows mac">My computer uses a cable</dt><dd data-only="windows mac">That's fine, as long as the cable goes to the same router that makes your Wi-Fi.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac handheld">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Install Ally Companion on the handheld</h2>
<p>Open this page in a browser <strong>on the handheld</strong>, such as Edge. The address is <strong>ally-companion.readthedocs.io</strong>. Then tap the button <strong>Download for Windows</strong>.</p>
<p><a class="md-button md-button--primary" href="https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe">Download for Windows</a></p>
<ol>
<li>Tap the downloaded file, <strong>Ally-Companion-Setup</strong>. You also find it in the <strong>Downloads</strong> folder.</li>
<li>If a blue window says <strong>Windows protected your PC</strong>, tap <strong>More info</strong>, then <strong>Run anyway</strong>.</li>
<li>Tap <strong>Next</strong>, then <strong>Install</strong>.</li>
<li>Leave the box ticked and tap <strong>Finish</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> Ally Companion opens on the handheld and asks <strong>Which device is this?</strong></p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Why does Windows warn me?</dt><dd>It warns about every app whose maker hasn't paid for a certificate. This app is free and has none yet. The warning says nothing about what is in the file, so only go on with the file from this page.</dd>
<dt>The browser says the file isn't commonly downloaded</dt><dd>In the list of downloads, open the <strong>⋯</strong> menu next to the file and choose <strong>Keep</strong>. If it asks again, choose <strong>Show more</strong>, then <strong>Keep anyway</strong>.</dd>
<dt>There's no "Run anyway"</dt><dd>The handheld may use <strong>Smart App Control</strong>, which blocks every app without a certificate. Don't turn that protection off for this.<span data-only="windows mac"> You can try the <a href="../GETTING_STARTED/#other-ways-to-connect-the-handheld">pairing file</a> instead.</span></dd>
<dt>Ally Companion didn't open</dt><dd>Open <strong>Ally Companion</strong> from the Start menu.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Let your computer connect</h2>
<ol>
<li>Tap <strong>This is my handheld</strong>.</li>
<li>Tap <strong>Connect It to My Computer</strong>.</li>
<li>If it asks <strong>Are you at home?</strong>, tap <strong>Yes, This Is My Home</strong>. Only do this on your own network.</li>
<li>Windows asks whether <strong>Windows PowerShell</strong> may make changes. That is the part of Windows that sets up the connection. Tap <strong>Yes</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> <strong>Waiting for your computer</strong>. Leave this open and keep the screen on.</p>
<p><img src="../images/connect-waiting.png" alt="The Setup Wizard on the handheld says: Waiting for your computer" loading="lazy" width="520"></p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>Windows doesn't ask me anything</dt><dd>Look at the bottom of the screen for a blinking shield and tap it.</dd>
<dt>I tapped No by mistake</dt><dd>Tap <strong>Try Again</strong>.</dd>
<dt>It asks for a password</dt><dd>This Windows account isn't an administrator. Sign in to Windows with the account that you set the handheld up with, then try again.</dd>
</dl></details>
</section>

<section class="step" data-paths="windows mac">
<p class="where" data-device>On your computer</p>
<h2 tabindex="-1">Connect the two</h2>
<ol>
<li>On your computer, the name of your handheld has appeared. Click <strong>Connect</strong> next to it.<img src="../images/connect-found.png" alt="The Setup Wizard on the computer shows ROG-ALLY with a Connect button next to it" loading="lazy" width="520"></li>
<li>Your computer now shows a code.<img src="../images/connect-code.png" alt="The computer shows the code K7QM-3XFP" loading="lazy" width="520"> Your handheld shows three codes. On the <strong>handheld</strong>, tap the one that is <strong>exactly the same</strong>. Both screens count down three minutes. For a new code, click <strong>New Code</strong> on the computer. You can do that at any time.<img src="../images/connect-tap.png" alt="The window on the handheld with three codes to choose from, and a button None of these" loading="lazy" width="520"></li>
<li>On your computer, click <strong>I Tapped It</strong>.</li>
<li>Wait. The first time, Windows on the handheld may need several minutes to download a part.</li>
</ol>
<p class="see"><strong>You should see:</strong> <strong>Paired with</strong> and your handheld's name. Click <strong>Next Step</strong>.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>My handheld doesn't appear</dt><dd>Check these in order: the handheld still says <strong>Waiting for your computer</strong>, both are on the same Wi-Fi and not on a guest network, and VPNs are off on both. If it still doesn't appear, open <strong>Other ways to connect</strong>, then <strong>Type the address of the handheld</strong>. The handheld shows its address while it waits.</dd>
<dt>None of the three codes is the same</dt><dd>Tap <strong>None of these</strong> on the handheld and click <strong>Cancel</strong> on the computer. Then try again. If it happens again, something else on your network answered. Don't go on.</dd>
<dt>It asks whether to replace the settings for remote access</dt><dd>Someone has already set up remote access on this handheld. If that wasn't you, ask whoever did it. Choosing <strong>Stop</strong> changes nothing.</dd>
<dt>"It is paired, but did not answer yet"</dt><dd>Wait a minute, then click <strong>Try Again</strong>.</dd>
</dl></details>
</section>

<section class="step" data-paths="handheld">
<p class="where">On your handheld</p>
<h2 tabindex="-1">Choose "Use It on Its Own"</h2>
<ol>
<li>Tap <strong>This is my handheld</strong>.</li>
<li>Tap <strong>Use It on Its Own</strong>. Nothing on your network can connect to the handheld this way.</li>
<li>Wait for the test to finish, then tap <strong>Next Step</strong>.</li>
</ol>
<p class="see"><strong>You should see:</strong> <strong>Back up your saves</strong>.</p>
<details><summary>Something went wrong?</summary>
<dl>
<dt>It doesn't ask which device this is</dt><dd>Tap <strong>Setup Wizard</strong> at the top of Ally Companion.</dd>
<dt>It says "Not connected yet"</dt><dd>Tap <strong>Try Again</strong>. If it fails again, close Ally Companion and open it once more.</dd>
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
