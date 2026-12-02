<?php
/** AWFT_AUTO_UPDATE_2026_V1: CLI-only database bridge; credentials stay in the site config. */
declare(strict_types=1);
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}

function auResult(array $value): void {
    echo 'AWFT_DB_RESULT:' . json_encode($value, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR) . PHP_EOL;
}

function auHasTable(mysqli $db, string $table): bool {
    $s = $db->prepare('SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=?');
    $s->bind_param('s', $table);
    $s->execute();
    $yes = (int)$s->get_result()->fetch_assoc()['n'] === 1;
    $s->close();
    return $yes;
}

function auInspect(mysqli $db, array $config): array {
    $required = ['stock','date','signal','executed_shares','trade_price','prev_total_asset','cash_flow_ratio','portfolio_weight'];
    $columns = array_column($db->query('SHOW COLUMNS FROM `reinforce`')->fetch_all(MYSQLI_ASSOC), 'Field');
    if (array_diff($required, $columns)) {
        throw new RuntimeException('reinforce 欄位與目前總覽格式不同，請先核對資料表。');
    }
    foreach (['reinforce', 'awft_overview_batches', 'awft_overview_snapshots'] as $table) {
        if (!auHasTable($db, $table)) {
            throw new RuntimeException('請先完成 2026 總覽更新包的安裝及第一次 SQL 匯入。');
        }
        $engine = $db->query("SELECT ENGINE FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='" . $table . "'")->fetch_assoc()['ENGINE'];
        if (strtoupper((string)$engine) !== 'INNODB') {
            throw new RuntimeException($table . ' 需要使用 InnoDB 才能在失敗時回復交易。請回傳資料表設定核對。');
        }
    }
    $batch = $db->query('SELECT * FROM `awft_overview_batches` WHERE `year`=2026')->fetch_assoc();
    if (!$batch) {
        throw new RuntimeException('資料庫還沒有 2026 年的總覽批次，請先完成第一次手動匯入。');
    }
    $snapshot = $db->prepare('SELECT COUNT(*) AS n FROM `awft_overview_snapshots` WHERE `batch_id`=? AND `date` BETWEEN ? AND ?');
    $snapshot->bind_param('sss', $batch['batch_id'], $batch['first_date'], $batch['last_date']);
    $snapshot->execute();
    $snapshots = (int)$snapshot->get_result()->fetch_assoc()['n'];
    $snapshot->close();
    $signals = $db->prepare('SELECT COUNT(*) AS n FROM `reinforce` WHERE `date` BETWEEN ? AND ?');
    $signals->bind_param('ss', $batch['first_date'], $batch['last_date']);
    $signals->execute();
    $records = (int)$signals->get_result()->fetch_assoc()['n'];
    $signals->close();
    $old = $db->query("SELECT YEAR(`date`) AS y,COUNT(*) AS n FROM `reinforce` WHERE `date`>='2021-01-01' AND `date`<'2026-01-01' GROUP BY YEAR(`date`) ORDER BY y")->fetch_all(MYSQLI_ASSOC);
    return ['batch' => $batch, 'snapshot_rows' => $snapshots, 'reinforce_rows' => $records,
            'previous_year_counts' => $old, 'configured_initial_cash' => $config['initial_cash'],
            'configured_fee_rate' => $config['cost_rate']];
}

function auBackup(mysqli $db, string $path): void {
    if (file_exists($path)) {
        throw new RuntimeException('本次資料庫備份檔已存在，請使用新的更新資料夾。');
    }
    $value = ['created_at_utc' => gmdate('c'), 'database' => 'us', 'year' => 2026,
        'reinforce' => $db->query("SELECT * FROM `reinforce` WHERE `date`>='2026-01-01' AND `date`<'2027-01-01' ORDER BY `date`,`stock`")->fetch_all(MYSQLI_ASSOC),
        'awft_overview_batches' => $db->query('SELECT * FROM `awft_overview_batches` WHERE `year`=2026')->fetch_all(MYSQLI_ASSOC),
        'awft_overview_snapshots' => $db->query("SELECT * FROM `awft_overview_snapshots` WHERE `date`>='2026-01-01' AND `date`<'2027-01-01' ORDER BY `date`")->fetch_all(MYSQLI_ASSOC)];
    $bytes = json_encode($value, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
    if (file_put_contents($path . '.tmp', $bytes, LOCK_EX) !== strlen($bytes) || !rename($path . '.tmp', $path)) {
        throw new RuntimeException('無法完成本次的 2026 年資料庫備份，已停止更新。');
    }
}

function auExportStatements(string $sql): array {
    // This exporter encodes every string as a UTF-8 hex literal. Delimiters can
    // therefore be split without a general-purpose SQL parser or quote guessing.
    $clean = preg_replace('/^[\t ]*--[^\r\n]*(?:\r?\n|$)/m', '', $sql);
    if ($clean === null || preg_match('/[\'"#]|\/\*|--/', $clean)) {
        throw new RuntimeException('匯入檔不是目前工具使用的十六進位字串 SQL 格式，已停止。');
    }
    $parts = array_values(array_filter(array_map('trim', explode(';', $clean)), static fn($p) => $p !== ''));
    if (!$parts || end($parts) !== 'COMMIT') {
        throw new RuntimeException('匯入檔缺少最後的交易完成標記。');
    }
    array_pop($parts); // Commit only after the database checks have passed.
    $started = false;
    $inserts = 0;
    foreach ($parts as $part) {
        if ($part === 'START TRANSACTION' && !$started) {
            $started = true;
        } elseif (!$started && ($part === 'USE `us`' || $part === 'SET NAMES utf8mb4'
            || preg_match('/^CREATE TABLE IF NOT EXISTS `(awft_overview_batches|awft_overview_snapshots)`\s*\(/D', $part))) {
            continue;
        } elseif ($started && preg_match('/^INSERT INTO `(reinforce|awft_overview_batches|awft_overview_snapshots)`\s*\(/D', $part)) {
            $inserts++;
        } else {
            throw new RuntimeException('匯入檔含有不支援的 SQL 指令或交易順序，已停止。');
        }
    }
    if (!$started || !$inserts) {
        throw new RuntimeException('匯入檔的交易或資料指令不完整。');
    }
    return $parts;
}

function auMysqlError(int $code): string {
    $prefix = 'MySQL 操作未完成（代碼 ' . $code . '）。';
    switch ($code) {
        case 1153:
        case 2020:
            return $prefix . '資料封包超過 max_allowed_packet；這是匯入大小限制，請確認已使用逐句匯入修正版。';
        case 2002:
        case 2003:
            return $prefix . '連不到設定的資料庫，請確認 MySQL 已啟動，以及網站設定的主機與連接埠。';
        case 1045:
            return $prefix . '資料庫拒絕登入，請核對 portfolio_config.php 的帳號密碼。';
        case 2006:
        case 2013:
            return $prefix . '執行期間連線中斷，請查看 MySQL 日誌與封包大小設定。';
        case 1049:
            return $prefix . '找不到網站設定的資料庫。';
        case 1054:
        case 1146:
            return $prefix . '資料表或欄位與總覽格式不一致，請先核對第一次匯入。';
        default:
            return $prefix . '請保留本次更新記錄，以便核對實際錯誤。';
    }
}

function auImport(mysqli $db, array $config, array $arguments): array {
    $sqlPath = realpath($arguments['sql'] ?? '');
    $completionPath = realpath($arguments['completion'] ?? '');
    $backup = $arguments['backup'] ?? '';
    if (!$sqlPath || !$completionPath || !$backup || !is_dir(dirname($backup))) {
        throw new RuntimeException('匯入檔、完成報告或備份路徑不完整。');
    }
    $completion = json_decode((string)file_get_contents($completionPath), true, 512, JSON_THROW_ON_ERROR);
    $sql = file_get_contents($sqlPath);
    if ($sql === false || ($completion['status'] ?? '') !== 'complete' || ($completion['year'] ?? null) !== 2026
        || !preg_match('/^[a-f0-9]{64}$/D', $completion['batch_id'] ?? '')
        || !hash_equals($completion['files']['01_import_2026.sql']['sha256'] ?? '', hash('sha256', $sql))
        || ($completion['files']['01_import_2026.sql']['bytes'] ?? -1) !== strlen($sql)
        || substr($completion['first_date'] ?? '', 0, 5) !== '2026-'
        || substr($completion['last_date'] ?? '', 0, 5) !== '2026-'
        || ($completion['reinforce_records'] ?? 0) !== ($completion['trading_days'] ?? -1) * 30
        || substr($sql, -8) !== "COMMIT;\n") {
        throw new RuntimeException('SQL 檔案與 2026 匯出完成報告不一致，已停止匯入。');
    }
    if (preg_match('/\b(DROP|DELETE|ALTER|TRUNCATE|GRANT|REVOKE)\b/i', $sql)) {
        throw new RuntimeException('這個匯入檔含有本工具不支援的指令，已停止。');
    }
    $statements = auExportStatements($sql);
    $packetLimit = (int)$db->query('SELECT @@SESSION.max_allowed_packet AS packet_size')->fetch_assoc()['packet_size'];
    foreach ($statements as $statement) {
        if ($packetLimit <= 0 || strlen($statement) + 1024 > $packetLimit) {
            throw new RuntimeException('單筆 SQL 超過資料庫封包上限（SQL ' . strlen($statement)
                . ' 位元組；上限 ' . $packetLimit . ' 位元組）。請保留這個訊息核對。');
        }
    }
    if ((int)$db->query("SELECT GET_LOCK('awft_auto_update_2026',0) AS acquired")->fetch_assoc()['acquired'] !== 1) {
        throw new RuntimeException('另一個更新程序正在匯入，請稍後再試。');
    }
    try {
        $before = auInspect($db, $config);
        if ((float)$before['batch']['initial_cash'] !== (float)$completion['initial_cash']) {
            throw new RuntimeException('本次初始本金與目前總覽不同，已停止自動更新。');
        }
        if ($completion['last_date'] < $before['batch']['last_date']) {
            throw new RuntimeException('本次資料截止日較舊，已停止匯入。');
        }
        auBackup($db, $backup);
        try {
            // Send one statement per request. The whole ~6 MB file must never
            // be passed to multi_query(), even though individual inserts fit.
            foreach ($statements as $statement) {
                $r = $db->query($statement);
                if ($r instanceof mysqli_result) {
                    $r->free();
                }
            }
            $after = auInspect($db, $config);
            if ($after['batch']['batch_id'] !== $completion['batch_id']
                || $after['batch']['first_date'] !== $completion['first_date']
                || $after['batch']['last_date'] !== $completion['last_date']
                || $after['batch']['model_sha256'] !== $completion['model_sha256']
                || $after['snapshot_rows'] !== $completion['trading_days']
                || $after['reinforce_rows'] !== $completion['reinforce_records']
                || $after['previous_year_counts'] !== $before['previous_year_counts']) {
                throw new RuntimeException('匯入後的日期、筆數或批次核對失敗，已回復本次交易。');
            }
            require_once $arguments['website'] . '/portfolio_2026.php';
            $snapshot = portfolio2026Load($db, $completion['last_date'], $config);
            foreach (['total_asset', 'cash'] as $key) {
                $actual = (float)($snapshot['summary'][$key] ?? -1);
                $expected = (float)$completion['last_day'][$key];
                if (!overview2026Near($actual, $expected)) {
                    throw new RuntimeException('匯入後的帳戶金額核對失敗，已回復本次交易。');
                }
            }
            $db->commit();
            return ['status' => 'updated', 'last_date' => $completion['last_date'],
                'batch_id' => $completion['batch_id'], 'records' => $completion['reinforce_records'],
                'summary' => $snapshot['summary']];
        } catch (Throwable $e) {
            try { $db->rollback(); } catch (Throwable $ignored) {}
            throw $e;
        }
    } finally {
        try { $db->query("SELECT RELEASE_LOCK('awft_auto_update_2026')"); } catch (Throwable $ignored) {}
    }
}

$connection = null;
try {
    $args = [];
    for ($i=1; $i<count($argv); $i+=2) {
        if (!isset($argv[$i+1]) || substr($argv[$i], 0, 2) !== '--') {
            throw new RuntimeException('資料庫工具參數不完整。');
        }
        $args[substr($argv[$i], 2)] = $argv[$i+1];
    }
    $website = realpath($args['website'] ?? '');
    if (!$website || !is_file($website . '/portfolio_config.php') || !is_file($website . '/portfolio_2026.php')) {
        throw new RuntimeException('找不到已完成 2026 串接的網站資料夾。');
    }
    $args['website'] = $website;
    $config = require $website . '/portfolio_config.php';
    $db = $config['database'] ?? [];
    if (($db['name'] ?? '') !== 'us' || !in_array($db['host'] ?? '', ['localhost','127.0.0.1','::1'], true)) {
        throw new RuntimeException('這份更新工具限定原本本機 XAMPP 的 us 資料庫。');
    }
    mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);
    $connection = new mysqli($db['host'], $db['user'], $db['password'], $db['name'], (int)$db['port']);
    $connection->set_charset('utf8mb4');
    if (($args['mode'] ?? '') === 'inspect') {
        auResult(['ok' => true, 'result' => auInspect($connection, $config)]);
    } elseif (($args['mode'] ?? '') === 'import') {
        auResult(['ok' => true, 'result' => auImport($connection, $config, $args)]);
    } else {
        throw new RuntimeException('不支援的資料庫操作。');
    }
    $connection->close();
    exit(0);
} catch (mysqli_sql_exception $e) {
    // SQL errors can include data or connection details; do not echo their raw text.
    auResult(['ok' => false, 'error' => auMysqlError((int)$e->getCode())]);
} catch (Throwable $e) {
    auResult(['ok' => false, 'error' => $e instanceof RuntimeException ? $e->getMessage() : '資料庫檢查或匯入未完成，請保留本次記錄。']);
}
if ($connection instanceof mysqli) { try { $connection->close(); } catch (Throwable $ignored) {} }
exit(1);
