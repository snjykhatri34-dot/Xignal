const { chromium } = require('playwright');
const fs = require('fs');

const API_KEY = 'bb_live_voeM0Hp-Pq5yrBxdyNKegR-Xma0';

const URLS = [
  'https://www.linkedin.com/in/bholanath-bandyopadhyay-b2ab191b',
  'https://www.linkedin.com/in/shashank-sacamuri',
  'https://www.linkedin.com/in/suneela-vaidyula-16379016',
  'https://www.linkedin.com/in/devashish-tripathi-2a3883117'
];

// ─── OPTIONAL: Add your LinkedIn cookies here for authenticated scraping ───
// If LinkedIn is showing login walls, grab your cookies from browser DevTools:
// DevTools → Application → Cookies → linkedin.com
// Paste the values for li_at and JSESSIONID below
const LI_COOKIES = [
  // { name: 'li_at', value: 'YOUR_LI_AT_COOKIE', domain: '.linkedin.com' },
  // { name: 'JSESSIONID', value: 'YOUR_JSESSIONID', domain: '.linkedin.com' },
];

async function getProjectId() {
  const res = await fetch('https://www.browserbase.com/v1/projects', {
    headers: { 'X-BB-API-Key': API_KEY }
  });
  const data = await res.json();
  if (!data || !data[0]) throw new Error('No projects found on your Browserbase account');
  console.log(`Using project: ${data[0].id}`);
  return data[0].id;
}

async function createSession(projectId) {
  const res = await fetch('https://www.browserbase.com/v1/sessions', {
    method: 'POST',
    headers: {
      'X-BB-API-Key': API_KEY,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ projectId })
  });
  const session = await res.json();
  if (!session.id) throw new Error(`Session creation failed: ${JSON.stringify(session)}`);
  return session;
}

async function extractProfileText(page) {
  // Wait for profile content to load
  await page.waitForTimeout(3000);

  // Check if we hit a login wall
  const url = page.url();
  if (url.includes('/login') || url.includes('/authwall')) {
    return { success: false, error: 'Hit LinkedIn login wall — see cookie instructions above' };
  }

  const text = await page.evaluate(() => {
    // Remove script, style, svg tags before extracting text
    const clone = document.body.cloneNode(true);
    clone.querySelectorAll('script, style, svg, noscript').forEach(el => el.remove());
    return clone.innerText;
  });

  // Clean up whitespace
  const cleaned = text
    .split('\n')
    .map(l => l.trim())
    .filter(l => l.length > 2)
    .join('\n');

  return { success: true, text: cleaned };
}

async function scrapeProfile(url, projectId) {
  console.log(`\nScraping: ${url}`);
  let browser;

  try {
    const session = await createSession(projectId);
    console.log(`  Session ID: ${session.id}`);

    browser = await chromium.connectOverCDP(
      `wss://connect.browserbase.com?apiKey=${API_KEY}&sessionId=${session.id}`
    );

    const context = browser.contexts()[0];

    // Inject cookies if provided
    if (LI_COOKIES.length > 0) {
      await context.addCookies(LI_COOKIES);
      console.log('  Injected LinkedIn cookies');
    }

    const page = context.pages()[0] || await context.newPage();

    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });

    const result = await extractProfileText(page);
    result.url = url;

    if (result.success) {
      console.log(`  ✓ Extracted ${result.text.length} characters`);
    } else {
      console.log(`  ✗ ${result.error}`);
    }

    return result;

  } catch (err) {
    console.log(`  ✗ Error: ${err.message}`);
    return { url, success: false, error: err.message };
  } finally {
    if (browser) await browser.close();
  }
}

async function main() {
  console.log('=== LinkedIn Profile Scraper via Browserbase ===\n');

  const projectId = await getProjectId();

  const results = [];

  for (const url of URLS) {
    const result = await scrapeProfile(url, projectId);
    results.push(result);
    // Rate limit — wait 3s between requests to avoid LinkedIn detection
    await new Promise(r => setTimeout(r, 3000));
  }

  fs.writeFileSync('profiles.json', JSON.stringify(results, null, 2));

  const succeeded = results.filter(r => r.success).length;
  console.log(`\n=== Done ===`);
  console.log(`${succeeded}/${results.length} profiles scraped successfully`);
  console.log(`Results saved to: profiles.json`);

  if (succeeded < results.length) {
    console.log('\n⚠ Some profiles failed. If you hit login walls, add your LinkedIn cookies at the top of the script.');
  }
}

main().catch(err => {
  console.error('Fatal error:', err);
  process.exit(1);
});
