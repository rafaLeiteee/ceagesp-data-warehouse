'''Collect CEAGESP flower quotations and append them to Supabase.'''

import json
import logging
import os
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as ec
from selenium.webdriver.support.ui import Select, WebDriverWait
from supabase import create_client


URL = os.environ['SELENIUM_URL']
SUPABASE_URL = os.environ['SUPABASE_URL']
SUPABASE_KEY = os.environ['SUPABASE_SERVICE_ROLE_KEY']
TABLE_NAME = os.environ['SUPABASE_PRICE_TABLE']
TIMEZONE = ZoneInfo('America/Sao_Paulo')
WAIT_SECONDS = 30
BATCH_SIZE = 500
TARGET_GROUP = 'FLORES'

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)s | %(message)s'
)
logger = logging.getLogger(__name__)


def get_driver():
    '''Start a headless Chrome browser suitable for GitHub Actions.'''
    options = webdriver.ChromeOptions()
    options.add_argument('--headless=new')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--window-size=1920,1080')
    return webdriver.Chrome(options=options)


def get_target_date():
    '''Return the previous Friday on Monday, otherwise the previous day.'''
    today = datetime.now(TIMEZONE).date()
    days_back = 3 if today.weekday() == 0 else 1
    return (today - timedelta(days=days_back)).strftime('%d/%m/%Y')


def parse_price(value):
    '''Convert a localized price into a two-decimal string or None.'''
    text = str(value or '').strip()
    if text in ('', '-', '--'):
        return None
    normalized = re.sub(r'[^\d,.-]', '', text)
    if ',' in normalized:
        normalized = normalized.replace('.', '').replace(',', '.')
    try:
        return str(Decimal(normalized).quantize(Decimal('0.01')))
    except InvalidOperation as exc:
        raise ValueError(f'Invalid price: {text!r}') from exc


def get_groups(driver):
    '''Read the latest available quotation date for each CEAGESP group.'''
    driver.get(URL)
    wait = WebDriverWait(driver, WAIT_SECONDS)
    wait.until(ec.presence_of_element_located((By.NAME, 'cot_grupo')))
    raw_groups = driver.execute_script('return JSON.stringify(Grupos);')
    if not raw_groups:
        raise RuntimeError('No quotation groups were found')
    groups = json.loads(raw_groups)
    latest = {}
    for group, dates in groups.items():
        if dates:
            latest[group] = max(
                datetime.strptime(value, '%d/%m/%Y') for value in dates
            ).strftime('%d/%m/%Y')
    return latest


def scrape_group(driver, group, target_date):
    '''Select a group and date, wait for fresh results, and parse price rows.'''
    wait = WebDriverWait(driver, WAIT_SECONDS)
    selector = wait.until(ec.presence_of_element_located((By.NAME, 'cot_grupo')))
    Select(selector).select_by_value(group)
    date_field = driver.find_element(By.NAME, 'cot_data')
    driver.execute_script('arguments[0].removeAttribute(\'readonly\');', date_field)
    date_field.clear()
    date_field.send_keys(target_date)

    old_tables = driver.find_elements(By.CLASS_NAME, 'contacao_lista')
    old_html = old_tables[0].get_attribute('innerHTML') if old_tables else None
    wait.until(ec.element_to_be_clickable((By.CSS_SELECTOR, '.d_block.btn.btn-success'))).click()

    def updated_table(current_driver):
        '''Return the results table only after its HTML changes.'''
        tables = current_driver.find_elements(By.CLASS_NAME, 'contacao_lista')
        if not tables:
            return False
        table = tables[0]
        html = table.get_attribute('innerHTML')
        if not html or html == old_html:
            return False
        return table

    table = wait.until(updated_table)
    rows = table.find_elements(By.TAG_NAME, 'tr')[2:]
    records = []
    for row in rows:
        values = [cell.text.strip() for cell in row.find_elements(By.TAG_NAME, 'td')]
        if not values:
            continue
        if len(values) != 7:
            raise ValueError(f'Unexpected row layout for group {group}: {values!r}')
        records.append({
            'category': group,
            'product': values[0],
            'classification': values[1],
            'unit': values[2],
            'lower_price': parse_price(values[3]),
            'commum_price': parse_price(values[4]),
            'upper_price': parse_price(values[5]),
            'kilograms': values[6]
        })
    if not records:
        raise RuntimeError(f'No rows returned for group {group}')
    return records


def load_records(client, records):
    '''Append records in batches while leaving database-generated fields unset.'''
    total = 0
    for start in range(0, len(records), BATCH_SIZE):
        batch = records[start:start + BATCH_SIZE]
        client.table(TABLE_NAME).insert(batch, returning='minimal').execute()
        total += len(batch)
        logger.info('Inserted %s of %s records', total, len(records))
    return total


def main():
    '''Extract only FLORES quotations and insert them into Supabase.'''
    target_date = get_target_date()
    logger.info('Starting CEAGESP extraction for %s', target_date)
    client = create_client(SUPABASE_URL, SUPABASE_KEY)
    driver = None
    try:
        driver = get_driver()
        groups = get_groups(driver)
        if TARGET_GROUP not in groups:
            raise RuntimeError(f'Group {TARGET_GROUP} is not available')
        latest_date = groups[TARGET_GROUP]
        if latest_date != target_date:
            raise RuntimeError(
                f'Group {TARGET_GROUP} latest quotation is {latest_date}, '
                f'but expected {target_date}'
            )
        logger.info('Starting extraction for group: %s', TARGET_GROUP)
        records = scrape_group(driver, TARGET_GROUP, target_date)
        logger.info('Extracted %s rows from %s', len(records), TARGET_GROUP)
        inserted = load_records(client, records)
        logger.info('Completed: %s records inserted', inserted)
    except Exception:
        logger.exception('CEAGESP pipeline failed')
        raise
    finally:
        if driver is not None:
            driver.quit()


if __name__ == '__main__':
    main()
