<?php
/**
 * Kurage 就労継続支援ナビ（kshuro）— MCP サーバー（stdio・1ファイル・依存なし・2026-12-05）。
 *
 * Claude Code / Claude Desktop / Codex などの AI から、画面と同じ事業所の検索と市区町村の様子を読む。
 *   - shuro_search … 住所から、通える範囲の就労移行支援・就労継続支援A型／B型・就労定着支援の事業所を距離順に（定員・営業時間・電話・サイト）
 *   - shuro_city   … 市区町村の種別ごとの件数と定員の合計、公表件数の推移、公表データから消えた事業所
 *   - shuro_office … 事業所1件の中身（法人・所在地・定員・平日／土日祝の営業時間・定休日・電話・サイト）
 * 中身は同じフォルダの kshuro.php の nearby()・city_stats()・geocode() と kshuro_data/kshuro.sqlite をそのまま読む（2か所に書かない）。
 * データは WAM NET 障害福祉サービス等情報公表システムのオープンデータ。**空き状況は公表されていないので返さない**（定員は受け入れ可能人数ではない）。
 * データベースは読むだけ。外に出るのは、住所を緯度経度に直すための国土地理院の住所検索への問い合わせだけ。入力は保存しない。
 *
 * 登録（Claude Code）:
 *   claude mcp add kshuro -- php /path/to/kshuro_mcp.php
 * プロトコル: MCP stdio transport（JSON-RPC 2.0・1行1メッセージ）。
 */
if (PHP_SAPI !== 'cli') { http_response_code(404); exit; }
define('KSHURO_AS_LIBRARY', true);
$_SERVER['PATH_INFO'] = '';
$_SERVER['SCRIPT_NAME'] = '/kshuro.php';
ob_start();
require __DIR__ . '/kshuro.php';
ob_end_clean();
if (!isset($db) || !($db instanceof PDO)) { fwrite(STDERR, "kshuro_data/kshuro.sqlite を開けません\n"); exit(1); }
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$PUBLIC = 'https://kurage.exbridge.jp/kshuro.php';

function ks_meta(): array { global $META, $LATEST; return ['as_of' => tp_label($LATEST), 'source' => 'WAM NET 障害福祉サービス等情報公表システム オープンデータ（独立行政法人福祉医療機構）', 'source_url' => $META['source_url'] ?? null]; }
function ks_kind(array $a): string
{
    global $KINDS;
    $k = trim((string)($a['kind'] ?? ''));
    if ($k !== '' && !in_array($k, $KINDS, true)) { throw new InvalidArgumentException('kind は次のどれかです: ' . implode('・', $KINDS)); }
    return $k;
}
function ks_row(array $r): array
{
    global $PUBLIC;
    return ['id' => (int)$r['id'], 'kind' => $r['kind'], 'name' => $r['name'], 'corp' => $r['corp'], 'address' => $r['pref'] . $r['city'] . $r['addr'],
        'capacity' => $r['capacity'] === null || $r['capacity'] === '' ? null : (int)$r['capacity'], 'tel' => $r['tel'] ?: null, 'url' => $r['url'] ?: null,
        'hours_weekday' => $r['hours_weekday'] ?: null, 'page' => $PUBLIC . '/office/' . $r['id']];
}
function ks_search(array $a): array
{
    global $db, $GSI;
    $q = trim((string)($a['address'] ?? ''));
    if ($q === '') { throw new InvalidArgumentException('address（住所）を入れてください'); }
    $kind = ks_kind($a);
    $km = max(1, min(50, (int)($a['km'] ?? 5)));
    $limit = max(1, min(40, (int)($a['limit'] ?? 20)));
    $g = geocode(mb_substr($q, 0, 200), $GSI);
    if (!$g['ok']) { throw new InvalidArgumentException('住所から場所を特定できませんでした（国土地理院の住所検索）。市区町村名だけでもう一度お試しください'); }
    $rows = [];
    foreach (nearby($db, $g['lat'], $g['lon'], $km, $kind, $limit) as $r) { $rows[] = ['km' => round($r['km'], 2)] + ks_row($r); }
    return ['address' => $g['title'], 'km' => $km, 'kind' => $kind ?: '就労系4種別すべて', 'count' => count($rows), 'offices' => $rows] + ks_meta()
        + ['note' => '空き状況は公表データに含まれないため返さない。定員は受け入れ可能人数ではない。見学・利用の相談は各事業所か相談支援事業所へ。'];
}
function ks_city(array $a): array
{
    global $db;
    $pref = trim((string)($a['pref'] ?? '')); $city = trim((string)($a['city'] ?? ''));
    if ($pref === '' || $city === '') { throw new InvalidArgumentException('pref（都道府県 例 愛知県）と city（市区町村 例 名古屋市）を入れてください'); }
    $ck = preg_replace('/(.+?市).+区$/u', '$1', $city);
    $cs = city_stats($db, $pref, $ck);
    if (!$cs['total'] && !$cs['series']) { throw new InvalidArgumentException('その市区町村の事業所は公表データにありません（都道府県と市区町村の書き方も確かめてください）'); }
    $series = [];
    foreach ($cs['series'] as $kind => $by) { foreach ($by as $tp => $n) { $series[$kind][tp_label($tp)] = $n; } }
    $gone = array_map(fn($r) => ['kind' => $r['kind'], 'name' => $r['name'], 'city' => $r['city'], 'last_capacity' => $r['capacity'], 'last_seen' => tp_label($r['last_tp'])], array_slice($cs['gone'], 0, 50));
    return ['pref' => $pref, 'city' => $ck, 'total' => $cs['total'], 'capacity_total' => $cs['capacity'], 'kinds' => $cs['kinds'], 'wards' => $cs['wards'],
        'published_counts' => $series, 'gone' => $gone, 'gone_total' => count($cs['gone'])] + ks_meta()
        + ['note' => 'published_counts は「公表された件数」で、事業所の数そのものではない（自治体の登録が進んだぶんが混ざる）。gone は公表データから番号が消えた事業所で、廃止したかどうかは公表されていない。'];
}
function ks_office(array $a): array
{
    global $db;
    $st = $db->prepare('SELECT * FROM offices WHERE id = ?'); $st->execute([(int)($a['id'] ?? 0)]); $r = $st->fetch();
    if (!$r) { throw new InvalidArgumentException('その事業所はありません（shuro_search の id）'); }
    return ks_row($r) + ['office_no' => $r['office_no'], 'hours_sat' => $r['hours_sat'] ?: null, 'hours_sun' => $r['hours_sun'] ?: null,
        'hours_holiday' => $r['hours_holiday'] ?: null, 'closed' => $r['closed'] ?: null] + ks_meta() + ['note' => '空き状況は公表されていない。最新の情報は事業所へ。'];
}

$TOOLS = [
    ['name' => 'shuro_search', 'description' => '住所から、通える範囲の就労移行支援・就労継続支援A型／B型・就労定着支援の事業所を距離順に。定員・平日の営業時間・電話・サイト。空き状況は公表されていないので返さない。',
        'inputSchema' => ['type' => 'object', 'properties' => ['address' => ['type' => 'string', 'description' => '住所（例 愛知県名古屋市中区栄3丁目）'],
            'kind' => ['type' => 'string', 'enum' => $KINDS, 'description' => '種別（省くと4種別すべて）'], 'km' => ['type' => 'integer', 'description' => '範囲（km・既定5・最大50）'],
            'limit' => ['type' => 'integer', 'description' => '件数（既定20・最大40）']], 'required' => ['address']]],
    ['name' => 'shuro_city', 'description' => '市区町村の就労系事業所の様子。種別ごとの件数と定員の合計、区ごとの件数、公表件数の推移、公表データから消えた事業所（最後に公表された時点つき）。',
        'inputSchema' => ['type' => 'object', 'properties' => ['pref' => ['type' => 'string', 'description' => '都道府県（例 愛知県）'], 'city' => ['type' => 'string', 'description' => '市区町村（例 名古屋市・豊田市）']], 'required' => ['pref', 'city']]],
    ['name' => 'shuro_office', 'description' => '事業所1件の中身。法人・所在地・定員・平日／土曜／日曜／祝日の営業時間・定休日・電話・サイト。',
        'inputSchema' => ['type' => 'object', 'properties' => ['id' => ['type' => 'integer', 'description' => 'shuro_search の id']], 'required' => ['id']]],
];
$FN = ['shuro_search' => 'ks_search', 'shuro_city' => 'ks_city', 'shuro_office' => 'ks_office'];

function ks_send(array $o): void { fwrite(STDOUT, json_encode($o, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"); fflush(STDOUT); }

while (($line = fgets(STDIN)) !== false) {
    $line = trim($line);
    if ($line === '') { continue; }
    $m = json_decode($line, true);
    if (!is_array($m)) { ks_send(['jsonrpc' => '2.0', 'id' => null, 'error' => ['code' => -32700, 'message' => 'Parse error']]); continue; }
    $id = $m['id'] ?? null; $method = (string)($m['method'] ?? '');
    if ($id === null) { continue; }
    if ($method === 'initialize') {
        ks_send(['jsonrpc' => '2.0', 'id' => $id, 'result' => ['protocolVersion' => (string)($m['params']['protocolVersion'] ?? '2025-06-18'), 'capabilities' => ['tools' => new stdClass()],
            'serverInfo' => ['name' => 'kshuro', 'version' => '1.0.0'],
            'instructions' => 'Kurage 就労継続支援ナビ（国の公開データから、通える範囲の就労移行支援・就労継続支援A型／B型・就労定着支援の事業所を距離順に出す）を読む窓口です。相談に来た方の住まいの近くの事業所を一覧にする、見学先の候補を整理する、地域の事業所の増減をまとめる、といった使い方をします。空き状況は公表されていないので「空いている」「受け入れ可能」とは言わず、定員は受け入れ可能人数ではないことを添えてください。消えた事業所を「廃止した」とは言わないでください。何も書き換えず、入力も保存しません。']]);
    } elseif ($method === 'ping') {
        ks_send(['jsonrpc' => '2.0', 'id' => $id, 'result' => new stdClass()]);
    } elseif ($method === 'tools/list') {
        ks_send(['jsonrpc' => '2.0', 'id' => $id, 'result' => ['tools' => $TOOLS]]);
    } elseif ($method === 'tools/call') {
        $name = (string)($m['params']['name'] ?? ''); $args = (array)($m['params']['arguments'] ?? []);
        if (!isset($FN[$name])) { ks_send(['jsonrpc' => '2.0', 'id' => $id, 'result' => ['content' => [['type' => 'text', 'text' => 'この道具は使えません: ' . $name]], 'isError' => true]]); continue; }
        try { $text = json_encode(($FN[$name])($args), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT); $err = false; }
        catch (InvalidArgumentException | TypeError | PDOException $e) { $text = $e->getMessage(); $err = true; }
        ks_send(['jsonrpc' => '2.0', 'id' => $id, 'result' => ['content' => [['type' => 'text', 'text' => $text]], 'isError' => $err]]);
    } else {
        ks_send(['jsonrpc' => '2.0', 'id' => $id, 'error' => ['code' => -32601, 'message' => 'Method not found: ' . $method]]);
    }
}
