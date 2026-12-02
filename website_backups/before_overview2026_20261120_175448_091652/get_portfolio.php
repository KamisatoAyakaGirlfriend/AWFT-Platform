<?php
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
ini_set('display_errors', '0');

function portfolioReply(array $data, int $code = 200): void
{
    http_response_code($code);
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
    exit;
}

$date = $_GET['date'] ?? '';
$model = $_GET['model'] ?? 'reinforce';
$country = $_GET['country'] ?? 'us';
if (!is_string($date) || !preg_match('/^\d{4}-\d{2}-\d{2}$/D', $date)) {
    portfolioReply(['error' => '請先選擇有效的日期。'], 400);
}
$parts = array_map('intval', explode('-', $date));
if (!checkdate($parts[1], $parts[2], $parts[0])) {
    portfolioReply(['error' => '日期不存在，請重新選擇。'], 400);
}
if ($model !== 'reinforce' || $country !== 'us') {
    portfolioReply(['error' => '當日投資組合目前提供美國股票 AWFT 回測。'], 400);
}
require_once __DIR__ . '/portfolio_calculations.php';
$config = require __DIR__ . '/portfolio_config.php';
try {
    mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);
    $db = $config['database'];
    $conn = new mysqli($db['host'], $db['user'], $db['password'], $db['name'], $db['port']);
    $conn->set_charset('utf8mb4');

    // AWFT_OVERVIEW_2026_V1: opening fills and closing values are stored separately.
    if (substr($date, 0, 4) === '2026') {
        require_once __DIR__ . '/portfolio_2026.php';
        $snapshot = portfolio2026Load($conn, $date, $config);
        $conn->close();
        portfolioReply($snapshot);
    }

    // One read transaction keeps the entire year's history from the same snapshot.
    $conn->begin_transaction(MYSQLI_TRANS_START_READ_ONLY);
    $stmt = $conn->prepare('SELECT `stock`,`date`,`signal`,`executed_shares`,`trade_price`,
        `prev_total_asset`,`cash_flow_ratio`,`portfolio_weight` FROM `reinforce`
        WHERE `date` >= ? AND `date` <= ? ORDER BY `date`,`stock`');
    $start = substr($date, 0, 4) . '-01-01';
    $stmt->bind_param('ss', $start, $date);
    $stmt->execute();
    $result = $stmt->get_result();
    $rows = $result->fetch_all(MYSQLI_ASSOC);
    $stmt->close();
    $conn->commit();
    $conn->close();
    portfolioReply(portfolioBuild($rows, $date, $config));
} catch (mysqli_sql_exception $e) {
    error_log('AWFT portfolio database: ' . $e->getMessage());
    portfolioReply(['error' => '無法讀取 AWFT 資料，請確認 MySQL 已啟動，且 reinforce 資料表包含交易價格與權重欄位。'], 503);
} catch (RuntimeException $e) {
    portfolioReply(['error' => $e->getMessage()], 422);
} catch (Throwable $e) {
    error_log('AWFT portfolio: ' . $e->getMessage());
    portfolioReply(['error' => '投資組合讀取失敗，請確認更新包的檔案均已放好。'], 500);
}
