# What's new in PawPoller

Generated from the release notes: each version's plain-language summary.

## [4.93.6] - 2026-12-14 - Fixes

> - While FurAffinity's bot check turns PawPoller away, PawPoller now waits before it tries again, also when the FurAffinity relay is on.
> - During that wait, FurAffinity checks try once a day at most, not once for each account in each round.
> - Fixed a short post with more parts showing "failed" for Bluesky or Mastodon when the first part was already up.
> - X no longer lists other people's posts as yours: a post you reposted, or the first post of a thread you answered.

## [4.93.5] - 2026-12-11 - Fixes

> - A Discord announcement for a piece with no rating now blurs its picture, as it does for adult work.
> - A journal posted with a piece that has no rating is now rated Adult, not General.
> - A very long run of spaces in a story's text no longer slows posting to a crawl.
> - Taking back a FurAffinity account's old pieces no longer moves numbers that another of your accounts saved for them.

## [4.93.4] - 2026-12-10 - Fixes

> - A piece with no rating now counts as Adult, even if your usual rating in Settings is General. A General-only site won't take it until you rate it.
> - The details form shows "Not rated" for a piece with no rating, and saving keeps it unrated.
> - A piece imported with no rating from its site is marked "Needs rating".
> - On a copy with no password, People, tag contacts and Characters can't be seen or changed from another computer.
> - On e621, an owner's name before their character's name is no longer a broken link.
> - "This one is mine" on a character or a person now stays after a paired desktop and server sync.
> - A chapter with no words isn't posted. The other chapters still go.
> - A new story no longer starts with sample text that could end up in a post.
> - A first post to SoFurry or AO3 that went up without every chapter now says so, and names the missing chapters.
> - A retried journal that fails again shows the time of the retry.
> - A FurAffinity account added again under the same name can take back its old pieces. They are listed first, and nothing moves until you say so.
> - "Make the files again" now makes Styled HTML and the PDF on every install, and saving a story's colours works.
> - A story made with New story can be posted one chapter at a time.
> - Podcast cover pictures now work when PawPoller keeps its data on a different drive from the temporary folder.
> - A failed check on Bluesky, Wattpad, Itaku or Threads no longer resets your numbers to 0.
> - No more false "new likes" alerts after a Bluesky, Wattpad, Itaku or Threads check fails.
> - Instagram views and reach no longer drop to 0 when a check can't read them.
> - Inkbunny and FurAffinity comments and faves that failed to load are fetched again on the next check.
> - Facebook no longer marks your posts as deleted when it sends back a broken answer.
> - When a site's gallery can't be read, the check now shows as failed, not as "nothing found".

## [4.93.3] - 2026-12-08 - Inkbunny rating fix and small fixes

> - Adult posts to Inkbunny are no longer marked "Strong Violence".
> - A post already on Inkbunny keeps that mark until you edit it there or update it from PawPoller.
> - A wrong password when you turn two-step sign-in on or off now counts toward the sign-in lockout.
> - Resetting your password from the console no longer turns two-step sign-in off while PawPoller is running.
> - The Start menu repair asks about each menu only once.
> - Updating and uninstalling work in a folder with a % in its name.
> - Saving settings tries again for a moment when another program has the file open.
> - Full Resync on FurAffinity reads every FA account, not only the main one.
> - A post that fails at once now tells you to fix the problem and post it again.
> - The Posting defaults card is now at the top of a persona's page, and Quick publish links to it.
> - On an imported Patreon post that needs it, the Patreon panel asks you to choose who sees it.
> - A desktop that copies its server's library no longer sends the server's scheduled posts a second time.
> - On Linux, PawPoller asks the keyring once more at sign-in before it gives up on your saved logins.
> - The Diagnostics checks now test what PawPoller really uses.
> - Several small security fixes: other web sites in your browser, Mastodon server addresses, announcements and Patreon pictures.

## [4.93.2] - 2026-12-04 - Fixes held back since November

> - Leaving a page before it finished loading no longer causes an error.
> - The "count this copy" question now ignores a click that was already on its way when it opened.
> - A queued post that fails for a reason another try can't fix, such as a missing file, now stops instead of trying again.
> - A post a site already accepted is no longer sent again, so it can't appear twice.
> - A SoFurry update with nothing to send now says so instead of reporting success.
> - The error reports setting now saves only a real yes or no.
> - A website that points its own address at your computer is no longer treated as you, sitting at that computer.

## [4.93.1] - 2026-12-02 - Posting switch fixes

> - When posting is switched off, the Scheduled page now has a "Turn posting on" button right there.
> - The posting switch in Settings → Publishing now saves as soon as you click it, without the Save button.
> - PawPoller's log now notes each time posting is switched on or off.
> - Saving other Publishing settings no longer switches posting back on.
> - A virus scan reading PawPoller's files at the wrong moment no longer makes it count as a new copy or forget its error reports.

## [4.93.0] - 2026-11-29 - Keep PawPoller running in the background

> - After updating, PawPoller asks once whether to keep running in the background and to open by itself when you sign in.
> - When it opens by itself at sign-in, PawPoller now starts with no window, just its icon by the clock, even if it updates first.
> - Opening PawPoller while it's already running now brings its window forward instead of starting a second copy.
> - Starting while your computer's keyring is still locked no longer leaves PawPoller without your saved site logins.
> - The installer's "Launch when Windows starts" box is gone: PawPoller asks you after setup instead.
> - A damaged settings file no longer wipes your saved site logins the next time something is saved.
> - PawPoller's log now says why a scheduled post went out late: posting switched off, the computer asleep, or PawPoller closed.
> - Uninstall is no longer offered on a server, and only the installed app can remove PawPoller's start-up and login entries.
> - The Logs screen opens on this computer's own log, and the desktop app has an Open logs folder button for bug reports.
> - Fixed a crash when you left the Library, Collections, Commissions or a few other pages before they had finished loading.
> - The Metadata drawer now saves stories rated "general" or "teen" without making you pick the rating again.
> - Stories rated General Audiences are no longer blurred in safe mode.
> - A copy installed for all users now says to run the latest Setup instead of pretending to update.
> - A copy at the top of a drive (like E:\) now asks to be moved into its own folder before it updates.
> - Ctrl+K's "Toggle theme" now opens Settings → Appearance, as it says.
> - Error reports you choose to send now say which file and line went wrong.
> - The Posting switch in Settings → Publishing now does what it says: while it's off, nothing is posted, Post now included.
> - If a post now says posting is switched off, turn it on in Settings → Publishing.
> - The Scheduled page now says when posting is switched off, instead of showing your posts as overdue with no reason.
> - Updating no longer deletes other files that share PawPoller's folder (for example, if you unzipped it straight into Downloads).
> - Uninstalling a copy you unzipped yourself now removes only PawPoller's own files, never the rest of the folder.
> - Settings switches and the background question now say so when a change couldn't be saved.

## [4.92.5] - 2026-11-22 - The Start menu reset item, for real this time

> - "Reset PawPoller password" now really appears in the Start menu on copies that update themselves. 4.92.4 meant to add it but skipped exactly those copies.
> - Updating inside the app no longer deletes PawPoller's uninstaller.
> - If Windows can't uninstall your copy, run the latest Setup once over the top. It puts the uninstaller back and keeps your data.
> - Locked out by two-step sign-in? The password reset page now says where to go: an emailed code only changes the password.
> - The reset steps now say to type "reset" in the Start menu. The item is listed under R, not next to PawPoller.

## [4.92.4] - 2026-11-21 - A password reset you can find, and staying signed in longer

> - New in Settings → Security → Staying signed in: choose how long Remember me keeps you signed in, 30 days, 90 days or a year.
> - Copies that update themselves now get "Reset PawPoller password" in the Start menu. Copies installed before late October were missing it.
> - If it still isn't there, the sign-in page now gives a line to paste into the Windows Run box instead.
> - The Windows password reset no longer shows a wall of error text when it turns two-step sign-in off. It always worked; it just looked broken.

## [4.92.3] - 2026-11-21 - A way back in after losing your two-step app

> - Lost your authenticator app and your backup codes? The password reset on your computer now offers to turn two-step sign-in off.
> - The sign-in page now says what to do if you've lost your authenticator app.

## [4.92.2] - 2026-11-20 - Two-step sign-in works with more authenticator apps

> - Two-step sign-in codes now work when they're pasted with a space in the middle, the way many authenticator apps show them ("123 456").
> - Backup codes now fit in the sign-in box. Before, the box cut them short, so a backup code could never sign you in.
> - Turning two-step sign-in on or off now tells you when a code is refused because a clock is wrong, and by roughly how much.
> - Authenticator apps set to show 7- or 8-digit codes, which Authy offers, now work too. Before, the box kept the wrong six digits.

## [4.92.1] - 2026-11-18 - The Publish to list says what it means

> - Scheduling or posting artwork from Start: the piece picker has an Upload new artwork button for when the piece isn't in your Library yet.
> - When a site can't take a piece, the reason is now written under that site in the Publish to list. Before, it only showed on hover, so never on a phone.
> - The Publish to list now starts with a line saying what the ticks, the faded sites and Other sites mean.
> - FurAffinity checks now ask FurAffinity for about a third as many pages, so its bot check should turn PawPoller away much less often.
> - New pieces and your newest 48 are still read at every check. Older FurAffinity pieces now update about once a day.
> - Totals and charts stay steady between checks: a piece that wasn't read keeps its last numbers.
> - Full resync on the FurAffinity page still reads every piece.

## [4.92.0] - 2026-11-17 - Announcements, and alerts you can close

> - PawPoller can now show you a short announcement from us, as one line under the top bar. Press Details to read it and ✕ to close it.
> - Announcements are for things like a site breaking for everyone, a security fix, or an outage. They are plain words only, never a link.
> - PawPoller never asks you to download anything from an address in an announcement.
> - They are fetched from GitHub, which sees your internet address as it does for updates. Nothing else about your copy is sent.
> - You can switch announcements off in Settings, under Announcements.
> - Each alert under Needs attention on the Platforms page now has a ✕. Closed ones fold into one line with Show.
> - A closed alert comes back by itself if the problem changes or happens again. The site's tile still says what is wrong.
> - Fixed Schedule on an artwork's page seeming to do nothing on a phone. The date and time now open right under the button.
> - Messages such as "Tick at least one site" now show next to Publish now and Schedule, not at the bottom of the list.

## [4.91.0] - 2026-11-15 - Bring in the art already on your Patreon page

> - Art already on your Patreon page can now come into your Library. Open the Library, choose Discovered, and press Import.
> - Each Patreon post in that list says who it is for: everyone, all paying members, or the tier's name.
> - Imported Patreon art says "Needs rating" until you rate it. It can't be posted or merged before that.
> - Rate one piece on its page, or tick several in the Library and use Set rating.
> - A piece from a paid post remembers who it was for, and you are told it was a paid post before you send it elsewhere.
> - If a paid post's tier no longer exists, pick who sees the piece before posting it to Patreon again.
> - Patreon text posts, polls and video posts are not imported.
> - On a copy with no password, importing from any site now needs the computer itself or a paired device.
> - If you use a paired desktop, update it too, so it knows which pieces still need a rating.
> - When FurAffinity turns a post down, you now see FurAffinity's own reason instead of a web address.
> - PawPoller no longer re-sends a post FurAffinity turned down, since it would fail the same way.
> - Posting a chaptered story from Telegram no longer puts a copy of the whole story on SquidgeWorld or SoFurry for each chapter.
> - A large drive with plenty of room left is no longer reported as nearly full, which could show a hosted seat as down.

## [4.90.0] - 2026-11-13 - Patreon

> - Patreon is now a posting site: send a picture or a story chapter to Patreon and choose which tiers can see it.
> - PawPoller posts through your own Patreon sign-in, because Patreon has no way for apps to post. Connect it in Accounts.
> - Mature work only goes to paid tiers on Patreon, and Adult work isn't sent to Patreon at all.
> - A locked post keeps its text and pictures for members. Its title, tags and cover are public, so the cover must be General.
> - Bold, italics, links, lists and quotes come through, and General pictures can go in the text with a caption and alt text.
> - A General picture post can be handed to Patreon to publish at a set time, or go to members first and turn public later.
> - Analytics and the Patreon page show your patrons, the money coming in and each tier's numbers.
> - How many patrons left shows only if you switch it on. New patrons always show.
> - Comments on your Patreon posts arrive in the Inbox, and each piece shows its Patreon likes and comments.
> - Patreon posts go out one at a time, at least 90 seconds apart.
> - Not yet: making a new collection for a story, Mature pictures in a post's text, and Patreon's own schedule for Mature work.
> - Patreon posting is new, so check your first few posts on Patreon itself.
> - Hosted seats will be asked to accept their updated terms once: they now mention Patreon figures.
> - On a copy with no password, someone else on your network can no longer delete anything.

## [4.89.0] - 2026-11-09 - Asked at a better moment

> - PawPoller now asks if it can count this copy just after it first checks your sites successfully, not only during sign-up.
> - It's still your choice: nothing is sent unless you say yes, and you can change your mind in Settings → Diagnostics.
> - If you left the box unticked at sign-up you'll be asked once more. A clear yes or No thanks is never asked again.
> - The privacy policy now lists everything a check-in sends, so you'll be asked to accept the new version once.
> - Your choices for check-ins, error reports and the Instagram picture relay now stay on each copy instead of syncing to a paired one.
> - Updating a story on AO3 or SoFurry can no longer add every chapter again when the site's chapter list fails to load.
> - If part of a story update fails on AO3, SquidgeWorld or SoFurry, PawPoller now says so and names the chapter.
> - Choosing "Post and track" in setup now switches posting on. If your scheduled posts never go out, turn on Posting in Settings under Publishing defaults.

## [4.88.11] - 2026-11-08 - Security fixes

> - Art and posts found on an account marked "Never post" are no longer offered for import into your Library or Posts.
> - Deleting a piece or a story can no longer reach the whole archive folder by mistake.
> - Saving the Turnstile login protection with the secret box left empty keeps your saved key instead of turning protection off.
> - Turnstile protection now has its own Turn off button.
> - Connecting or adding a Mastodon account only accepts a public server address starting with https.
> - On a hosted PawPoller, the artwork, story and backup folders stay inside its own storage.
> - FurAffinity's journal page and sign-in pages in the desktop app can no longer pop up a Windows message box.

## [4.88.10] - 2026-11-06 - A tighter desktop window

> - The desktop app's window gives its pages only the buttons they use, and only on PawPoller's own pages.
> - Changing your story, artwork or backup folder in the desktop app now asks you in a desktop box first.
> - Restoring a backup keeps this computer's own folders and gallery-dl program instead of taking them from the backup.
> - The desktop app no longer lets a page use your camera, microphone or screen.
> - Adding art from a file in the desktop app takes only a file you picked from your computer.
> - A link in the desktop app's window can no longer start another program on your computer.

## [4.88.9] - 2026-11-05 - Pen names kept apart, small safety fixes

> - A piece that belongs to one pen name can no longer be posted or scheduled on another pen name's account.
> - Your server key is never sent over plain http: pairing, Settings → Publishing and the archive uploads all refuse such an address.
> - On a hosted seat, a mistyped size limit no longer stops moving files from uploading; the normal 20 GB applies.
> - The Publish button on a post's board now works, and says how many sites failed if any did.
> - Publishing a story's draft now uses the account the chapter was posted on, and a chapter number past the end is refused.
> - The setup guide is split: one short guide for each way of installing, and one for after you install.
> - A failed post that is tried again keeps your draft choice and pen name.
> - DeviantArt literature no longer shows the hidden marker lines from your story file.
> - Saving a story in the editor on Windows no longer changes the line endings of the whole file.
> - The Instagram setup guide now goes one click at a time, and every setup guide has tick boxes that remember your place.

## [4.88.8] - 2026-11-04 - Safer versions, the right chapter, small safety fixes

> - In safe mode, an adult version of a piece now stays blurred, in the version strip and after you switch to it.
> - A cleaner version of a picture no longer goes out with the adult picture's thumbnail.
> - Posting chapter 1 of a long story no longer picks up chapter 10's file.
> - Toyhouse sign-ins keep the account's own name, and a refused sign-in no longer leaves an empty account behind.
> - The Inbox no longer fills with every Toyhouse comment ever: ones over a year old count as handled, as on other sites.
> - Moving to another PawPoller: if saving stops part-way, everything is put back; if copying pictures stops, it says why and how to finish.
> - Moving files made from now on are much harder to unlock without the phrase. Older moving files still open.
> - On a hosted seat, a move bigger than the seat's 20 GB is refused before it starts uploading.
> - Pressing Post again (or in a second tab) while the same thing is still posting no longer sends it twice.
> - Scheduling something that's already scheduled for that site now asks before scheduling it a second time.
> - Pictures now go out without their hidden details, like where a photo was taken, the phone or camera, and your art app's name.
> - Your stored pictures are never changed: PawPoller sends a cleaned copy. Turn it off in Settings → Posting.
> - If a picture's details can't be removed, the result, the bell and the posting log say so, and the check before posting warns you first.
> - The desktop app can now move to a different server: choose Change server… in its tray menu or on its "can't reach your server" page.
> - It checks the new address and key before saving anything, and shows which server you're moving to; if something's wrong, nothing changes.
> - Fixed a gap that let pages on your server read the desktop app's own key for it.
> - Links a page opens in a new window now only go to your web browser or email app, never to other programs.
> - Saving Settings → Publishing no longer disconnects a paired desktop.
> - A paired desktop's Never post list and server connection now stay on that device instead of syncing across.
