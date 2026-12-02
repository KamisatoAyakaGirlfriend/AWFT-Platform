<?php
/** AWFT_OVERVIEW_2026_V1: verified close snapshots from the next-open simulator. */
declare(strict_types=1);

function overview2026Number($value, string $label): float
{
    if (!is_numeric($value) || is_bool($value) || !is_finite((float)$value)) {
        throw new RuntimeException('2026 快照的' . $label . '不完整，請重新匯出及匯入。');
    }
    return (float)$value;
}

function overview2026Near(float $a, float $b): bool
{
    return abs($a - $b) <= max(0.000001, max(abs($a), abs($b)) * 1.0e-9);
}

function overview2026Validate(array $payload, string $date, array $batch, array $tickers): array
{
    if (($payload['schema_version'] ?? null) !== 1 || ($payload['status'] ?? '') !== 'ok'
        || ($payload['date'] ?? '') !== $date || ($payload['model'] ?? '') !== 'reinforce'
        || ($payload['batch_id'] ?? '') !== $batch['batch_id']
        || ($payload['account_mode'] ?? '') !== 'annual_reset_next_open'
        || ($payload['currency'] ?? '') !== 'USD'
        || !isset($payload['rows'], $payload['summary'])
        || !is_array($payload['rows']) || count($payload['rows']) !== 30
        || !is_array($payload['summary'])) {
        throw new RuntimeException('2026 投資組合快照格式或匯入批次不一致，請重新匯出及匯入。');
    }
    $stocks = array_column($payload['rows'], 'stock');
    sort($stocks, SORT_STRING);
    sort($tickers, SORT_STRING);
    if (count($tickers) !== 30 || $stocks !== $tickers) {
        throw new RuntimeException('2026 快照的股票清單與網站設定不一致。');
    }
    $summary = $payload['summary'];
    $cash = overview2026Number($summary['cash'] ?? null, '現金');
    $equity = overview2026Number($summary['total_asset'] ?? null, '總資產');
    if ($cash < 0 || $equity <= 0) {
        throw new RuntimeException('2026 的現金或總資產不合法。');
    }
    $sum = 0.0;
    $weight = 0.0;
    $held = 0;
    $previous = null;
    $counts = ['Buy' => 0, 'Sell' => 0, 'Hold' => 0];
    foreach ($payload['rows'] as $r) {
        if (!is_array($r) || ($r['date'] ?? '') !== $date) {
            throw new RuntimeException('2026 快照包含錯誤的明細日期。');
        }
        $a = overview2026Number($r['executed_shares'] ?? null, '成交股數');
        $q = overview2026Number($r['holdings'] ?? null, '持股數');
        $p = overview2026Number($r['trade_price'] ?? null, '交易價格');
        $c = overview2026Number($r['close_price'] ?? null, '收盤價');
        $ref = overview2026Number($r['reference_price'] ?? null, '昨日參考價');
        $prev = overview2026Number($r['prev_total_asset'] ?? null, '昨日總資產');
        $flow = overview2026Number($r['cash_flow_ratio'] ?? null, '估算現金流占比');
        $actual = overview2026Number($r['actual_cash_flow_ratio'] ?? null, '成交現金流占比');
        $w = overview2026Number($r['portfolio_weight'] ?? null, '持股權重');
        $value = overview2026Number($r['market_value'] ?? null, '持股市值');
        $signal = $a > 0 ? 'Buy' : ($a < 0 ? 'Sell' : 'Hold');
        if ($q < 0 || $a !== floor($a) || $q !== floor($q) || $p <= 0 || $c <= 0
            || $ref <= 0 || $prev <= 0 || $w < 0 || $w > 1
            || ($r['signal'] ?? '') !== $signal
            || !overview2026Near($q * $c, $value)
            || !overview2026Near($value / $equity, $w)
            || !overview2026Near(-$a * $ref / $prev, $flow)
            || !overview2026Near(-$a * $p / $prev, $actual)
            || ($previous !== null && !overview2026Near($prev, $previous))) {
            throw new RuntimeException('2026 的成交、持股、權重或現金流不一致，請重新匯出及匯入。');
        }
        $previous = $prev;
        $sum += $value;
        $weight += $w;
        $held += $q > 0 ? 1 : 0;
        $counts[$signal]++;
    }
    if (!overview2026Near($cash + $sum, $equity)
        || !overview2026Near($cash / $equity, overview2026Number($summary['cash_weight'] ?? null, '現金占比'))
        || !overview2026Near($weight, overview2026Number($summary['stock_weight'] ?? null, '股票占比'))
        || !overview2026Near($weight + $cash / $equity, 1.0)
        || ($summary['stock_count'] ?? null) !== 30 || ($summary['held_count'] ?? null) !== $held
        || ($summary['action_counts'] ?? null) !== $counts) {
        throw new RuntimeException('2026 的現金、持股與總資產無法核對，請重新匯出及匯入。');
    }
    $payload['source'] = ['first_date' => $batch['first_date'], 'last_date' => $batch['last_date'],
        'initial_cash' => (float)$batch['initial_cash'], 'model_sha256' => $batch['model_sha256'],
        'data_created_at_utc' => $batch['data_created_at_utc']];
    return $payload;
}

function portfolio2026Load(mysqli $conn, string $date, array $config): array
{
    $empty = ['status' => 'empty', 'date' => $date, 'model' => 'reinforce', 'rows' => [],
        'message' => '該日尚無 2026 AWFT 帳戶快照，請先執行匯出工具並匯入 01_import_2026.sql。'];
    try {
        // One joined statement reads the active batch and matching snapshot together.
        $stmt = $conn->prepare('SELECT b.*, s.payload FROM awft_overview_batches b
            LEFT JOIN awft_overview_snapshots s ON s.date = ? AND s.batch_id = b.batch_id
            WHERE b.year = 2026');
        $stmt->bind_param('s', $date);
        $stmt->execute();
        $batch = $stmt->get_result()->fetch_assoc();
        $stmt->close();
    } catch (mysqli_sql_exception $e) {
        if ((int)$e->getCode() === 1146) {
            return $empty;
        }
        throw $e;
    }
    if (!$batch || $date < $batch['first_date'] || $date > $batch['last_date'] || $batch['payload'] === null) {
        return $empty;
    }
    $payload = json_decode($batch['payload'], true);
    if (!is_array($payload) || json_last_error() !== JSON_ERROR_NONE) {
        throw new RuntimeException('2026 快照讀取失敗，請重新匯入完整的 SQL 檔。');
    }
    return overview2026Validate($payload, $date, $batch, $config['tickers']);
}
