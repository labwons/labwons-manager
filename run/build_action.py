import pylabwons as lw
import pylabwons_stub as lws
import os
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEPLOY_REPO = ROOT / 'repo'          # BUILD LABWONS 가 체크아웃하는 labwons/labwons (워크플로와 같은 경로)
STOCK_REPORT_JOBS = 3
STOCK_REPORT_TIMEOUT = 30 * 60


def deploy_stock_reports(logger=print):
    """STATUS 섹션 종목 리포트(docs/stocks/{ticker}/)를 생성해 배포 저장소에 반영한다.

    DEPLOY LABWONS 워크플로(워크플로 파일은 수정할 수 없음)의 Deploy 단계는
    `cp data/src/html/marketmap.html repo/docs/index.html` 뒤 `repo` 를 `git add .` 하여
    커밋·푸시한다. 그래서 같은 파일을 빌드 직후 미리 반영한 다음, labwons 저장소의
    `src/build/stockreports.py` 를 cwd=repo 로 실행한다. 이 스크립트가
    `docs/stocks/{ticker}/index.html` 을 만들고 `sitemap.xml`·`feed.xml` 을 갱신하며
    STATUS 항목도 `/stocks/{ticker}/` 로 링크하므로, 이어지는 Deploy 단계의
    `git add .` 이 리포트를 함께 푸시한다.

    리포트 생성 실패·지연은 빌드와 배포를 막지 않는다(경고만 남긴다).
    """
    if os.environ.get('LABWONS_SKIP_STOCK_REPORTS'):
        logger('- STOCK REPORTS: SKIPPED (LABWONS_SKIP_STOCK_REPORTS)')
        return

    source = ROOT / 'data/src/html/marketmap.html'
    docs = DEPLOY_REPO / 'docs'

    if not docs.is_dir():
        logger(f'- STOCK REPORTS: SKIPPED (no deploy checkout: {DEPLOY_REPO})')
        return
    if not source.is_file():
        logger(f'- STOCK REPORTS: WARNING market map html missing: {source}')
        return
    if not (DEPLOY_REPO / 'src/build/stockreports.py').is_file():
        logger(f'- STOCK REPORTS: WARNING stockreports.py missing in {DEPLOY_REPO}')
        return

    # Deploy 단계와 같은 내용으로 먼저 맞춰, STATUS 섹션을 이번 빌드 기준으로 읽게 한다.
    try:
        shutil.copyfile(source, docs / 'index.html')
        logger('- STOCK REPORTS: docs/index.html synced with this build')
    except OSError as error:
        logger(f'- STOCK REPORTS: WARNING could not sync docs/index.html: {error}')
        return

    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join(
        [_ for _ in (str(DEPLOY_REPO), env.get('PYTHONPATH', '')) if _]
    )
    command = [sys.executable, '-m', 'src.build.stockreports',
               '--docs', 'docs', '--jobs', str(STOCK_REPORT_JOBS)]

    try:
        result = subprocess.run(
            command,
            cwd=str(DEPLOY_REPO),
            env=env,
            capture_output=True,
            text=True,
            timeout=STOCK_REPORT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger(f'- STOCK REPORTS: WARNING timed out after {STOCK_REPORT_TIMEOUT}s (deploy continues)')
        return
    except (OSError, subprocess.SubprocessError) as error:
        logger(f'- STOCK REPORTS: WARNING not generated: {type(error).__name__}: {error} (deploy continues)')
        return

    for line in (result.stdout or '').splitlines():
        logger(f'  | {line}')

    errors = [line for line in (result.stderr or '').splitlines() if line.strip()]
    for line in errors[:30]:
        logger(f'  ! {line}')
    if len(errors) > 30:
        logger(f'  ! ... {len(errors) - 30} more warning lines')

    if result.returncode == 0:
        logger('- STOCK REPORTS: DONE')
    else:
        logger(f'- STOCK REPORTS: WARNING exit code {result.returncode} (deploy continues)')


if __name__ == "__main__":
    logger = lw.Logger(console=True)
    logger(f'RUNS ON {lws.HOST.upper()} / {lws.RUNTIME.upper()}'.replace("WORKFLOW_", ""))
    logger(f'- RUN TIME: {os.environ.get("TIMESTAMP", "*")}')

    try:
        if lws.HOST == 'github_action':
            lw.login_krx(os.environ['KRX_ID'], os.environ['KRX_PW'])
            logger('- KRX LOG IN SUCCESS')
    except (KeyError, ValueError, Exception) as e:
        logger(f'- KRX LOG IN FAILED: {e}')

    baseline = lws.Baseline(logger=logger)
    if lws.HOST == 'github_action':
        baseline.number.progress_bar = False
    baseline.build()

    logger(f'[DEPLOY]')
    market_map = lws.MarketMap(logger=logger)
    market_map.deploy()

    market_bub = lws.MarketBubble(logger=logger)
    market_bub.deploy()

    logger(f'[STOCK REPORTS]')
    deploy_stock_reports(logger)

    release = lws.Release(logger=logger)

    if baseline.log.baseline.date.endswith("15:30") and \
       (15 <= baseline.td.clock().hour <= 20):
        if not 'BREVO' in os.environ:
            raise SystemExit

        logger(f'[RELEASE]')
        release.as_excel()
        logger(f'| RELEASE EXCEL')

        mail = lws.Mailing(api=os.environ['BREVO'], logger=logger)
        mail.sender.name = release.ID
        mail.subject = f'[{release.ID}] 시장 데이터베이스({release.log.baseline.date})'
        mail.content = release.note
        mail.attach(release.path)
        mail.send()

    if lws.HOST == 'github_action':
        telegram = lws.Telegram()
        telegram.token = os.environ['TELEGRAM_TOKEN']
        telegram.chat_id = os.environ['TELEGRAM_ID']
        telegram(release.build_note)
