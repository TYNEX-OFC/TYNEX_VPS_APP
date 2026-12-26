# TYNEX VPS CREATOR — ওয়েবসাইট

## ১. বটের ইমেজ পাবলিশ (Render-ব্যবহারকারীদের জন্য)
এই রিপো **private** থাকতে পারবে। `.github/workflows/publish-image.yml` `main`-এ push
করলেই `bot/` ফোল্ডার থেকে একটা Docker ইমেজ বানিয়ে `ghcr.io`-তে তুলবে।
প্রথমবার: GitHub → Profile → Packages → tynex-vps → Package settings →
Change visibility → **Public**। (ইমেজ public, সোর্স কোড private-ই থাকে।)
`server.py`-তে `RENDER_IMAGE` নামটা মিলিয়ে নিন।

## ২. ওয়েবসাইট হোস্ট করা
এই ফোল্ডারটাই (bot ফোল্ডার সহ) Railway বা Render-এ একটা **আলাদা** service হিসেবে
ডিপ্লয় দিন (এটা আরেকটা ছোট ওয়েবসাইট, যেটা অন্য মানুষের জন্য TYNEX VPS বট বানায়)।
- Start command: `python server.py`
- কোনো Variable লাগবে না; `PORT` platform নিজেই দেয়।

## ৩. ব্যবহার
ওয়েবসাইট খুললেই চ্যানেলে জয়েনের পেজ, তারপর Platform বেছে টোকেন দিয়ে Deploy।

## নিরাপত্তা
- প্রতিটা ভিজিটরের session আলাদা (ব্রাউজার কুকি দিয়ে), কেউ অন্যের লগ/টোকেন দেখতে পারবে না।
- টোকেন শুধু মেমোরিতে, ডিপ্লয় চলাকালীন সময়ের জন্য থাকে; ডিস্কে কিছু লেখা হয় না।
- IP প্রতি ১০ মিনিটে সর্বোচ্চ ৫টা চেষ্টার সীমা আছে।
- কোনো অ্যানালিটিক্স/ট্র্যাকার নেই।
