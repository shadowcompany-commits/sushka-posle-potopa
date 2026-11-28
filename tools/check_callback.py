"""Проверка обратного звонка только на опубликованной странице слива."""
import asyncio
import os
import re
import sys
from urllib.parse import unquote, urlsplit

from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright

HOST = "sushka-moskva.ru"
PATH = "/sliv-vody-s-natyazhnogo-potolka"
LANDING = "https://" + HOST + PATH
LABEL = re.compile("заказать обратный звонок", re.IGNORECASE)
PUBLIC_ASSETS = {
    "static.tildacdn.com", "static3.tildacdn.com", "static.tildacdn.net",
    "static.tildacdn.info", "neo.tildaapi.com", "fonts.tildacdn.com",
}
FORM_REACHED = """fragment => {
  const targets = [
    document.getElementById(fragment), document.getElementsByName(fragment)[0],
    ...[...document.querySelectorAll('[data-tooltip-hook]')]
      .filter(node => node.dataset.tooltipHook === '#' + fragment)
  ].filter(Boolean);
  const visible = el => el && el.getClientRects().length > 0
    && (el.checkVisibility ? el.checkVisibility({opacityProperty: true, visibilityProperty: true})
                           : getComputedStyle(el).visibility !== 'hidden');
  const inView = el => {
    const box = el.getBoundingClientRect();
    return box.bottom >= 0 && box.top < innerHeight && box.right >= 0 && box.left < innerWidth;
  };
  return targets.some(node => {
    const blocks = [node];
    // A Tilda anchor block can stand immediately before the callback form.
    if (node.matches('a[name], .t-anchor')) {
      const next = node.closest('.t-rec')?.nextElementSibling;
      if (next) blocks.push(next);
    }
    return blocks.some(block => {
      const forms = block.matches('form') ? [block] : [...block.querySelectorAll('form')];
      return forms.some(form => visible(form.querySelector('input[type="tel"]'))
        && visible(form.querySelector('button[type="submit"], input[type="submit"], .t-submit'))
        && (inView(form) || (visible(node) && inView(node))));
    });
  });
}"""


def ceiling_url(url):
    return url.scheme == "https" and url.netloc == HOST and url.path == PATH


async def read_only(route):
    request = route.request
    url = urlsplit(request.url)
    document = (request.resource_type == "document" and ceiling_url(url)
                and request.frame.parent_frame is None)
    asset = (request.resource_type in {"script", "stylesheet", "font"}
             and url.scheme == "https" and url.netloc in PUBLIC_ASSETS)
    tracking = any(k in url.path.lower() for k in ("metrika", "tilda-event", "tilda-stat", "analytics"))
    if request.method == "GET" and (document or asset) and not tracking:
        await route.continue_()
    else:
        await route.abort()


async def open_landing(context):
    page = await context.new_page()
    page.set_default_navigation_timeout(45000)
    response = await page.goto(LANDING, wait_until="domcontentloaded")
    if not response or response.status != 200 or not ceiling_url(urlsplit(page.url)):
        raise RuntimeError("Не удалось получить опубликованную потолочную страницу.")
    return page


async def run_view(browser, width, height):
    size = f"{width}×{height}"
    context = await browser.new_context(viewport={"width": width, "height": height}, service_workers="block")
    try:
        await context.route("**/*", read_only)
        page = await open_landing(context)
        number = await page.get_by_role("link", name=LABEL).count()
        if not number:
            raise RuntimeError("Не найдена видимая кнопка «Заказать обратный звонок».")
        passed = True
        for index in range(number):
            if index:
                await page.close()
                page = await open_landing(context)
            button = page.get_by_role("link", name=LABEL).nth(index)
            target = urlsplit(await button.evaluate("node => node.href"))
            if not ceiling_url(target) or not target.fragment:
                print(f"{size}, кнопка {index + 1} — отсутствует ссылка на форму этой страницы.", flush=True)
                passed = False
                continue
            try:
                await button.click(timeout=8000)
                await page.wait_for_function(FORM_REACHED, arg=unquote(target.fragment), timeout=10000)
            except BrowserError:
                print(f"{size}, кнопка {index + 1} — клик не привёл к видимой форме.", flush=True)
                passed = False
                continue
            print(f"{size}, кнопка {index + 1} — форма доступна после клика.", flush=True)
        return passed
    except (BrowserError, RuntimeError) as exc:
        problem = str(exc) if isinstance(exc, RuntimeError) else "Ошибка загрузки сайта или браузера."
        print(f"{size} — {problem}", flush=True)
        return False
    finally:
        await context.close()


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        try:
            results = [await run_view(browser, w, h) for w, h in [(390, 844), (1440, 900)]]
            return 0 if all(results) else 1
        finally:
            await browser.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
