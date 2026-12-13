<?php
// What PHP makes of each string literal a config-database.inc can hold, for
// `test_php_install.py`. Regenerate strings.json with PHP's CLI in the server
// image (installer/docker/Dockerfile, which testing/docker/run-suite.sh
// builds):
//
//   docker run --rm -v "$PWD:/p:ro" --entrypoint php <image> /p/sweep.php > strings.json
//
// Each entry is a literal's source, whether PHP reads it as one constant
// string, and its value as hex when it is one. A literal is not one when it
// does not parse, or when PHP interpolates a variable into it, which it
// reports as an undefined variable (the server image has no tokenizer
// extension).

$sources = array();
for ($i = 0x20; $i <= 0x7e; $i++) {
  $c = chr($i);
  // Each printable character after a backslash, a dollar sign and a brace,
  // in either quote.
  foreach (array('"a\\' . $c . 'b"', "'a\\" . $c . "b'", '"a$' . $c . 'b"',
                 '"a{' . $c . 'b"', '"a' . $c . 'b"', "'a" . $c . "b'")
           as $source) {
    $sources[] = $source;
  }
}
// The escapes that read more than one character after the backslash.
foreach (array('"\\0"', '"\\07"', '"\\101"', '"\\1012"', '"\\377"', '"\\400"',
               '"\\777"', '"\\x4"', '"\\x41"', '"\\x412"', '"\\x4g"', '"\\X41"',
               '"\\xg"', '"\\u{41}"', '"\\u{1F600}"', '"\\u{0}"', '"\\u{D800}"',
               '"\\u{10FFFF}"', '"\\u{110000}"', '"\\u{}"', '"\\u{zz}"', '"\\u{41"',
               '"\\u41"', '"a\\\\"', '"\\\\\\""', '"$"', '"{$"', '"\\{$a}"',
               '"{\\$a}"', '"\\$a"', '"$\\a"', "'a\\\\'", "'\\\\\\''", "'\\\\\\\\'",
               "'C:\\\\Users\\\\Den\\\\derbynet.sqlite3'",
               '"C:\\Users\\Den\\new\\x.sqlite3"',
               '"sqlite:/var/lib/derbynet/2016/Pack 1/derbynet.sqlite3"',
               "'é'", '"é"', '"\\é"', '"$é"')
         as $source) {
  $sources[] = $source;
}

$out = array();
foreach ($sources as $source) {
  $warnings = array();
  set_error_handler(function ($no, $message) use (&$warnings) {
    $warnings[] = $message;
    return true;
  });
  try {
    $value = eval('return ' . $source . ';');
    $parsed = true;
  } catch (ParseError $e) {
    $parsed = false;
  }
  restore_error_handler();
  $interpolated = count(preg_grep('/variable/i', $warnings)) > 0;
  $constant = $parsed && !$interpolated;
  $out[] = json_encode(array('source' => $source, 'constant' => $constant,
                             'value' => $constant ? bin2hex($value) : null),
                       JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
}
echo "[\n", implode(",\n", $out), "\n]\n";
