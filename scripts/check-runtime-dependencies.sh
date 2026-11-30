#!/bin/sh
# Runs in the built image, with no network or deployment state.
set -eu
cat /etc/alpine-release /etc/apk/repositories
cat /lib/apk/db/installed
nginx -v 2>&1
php -r '
require "/etc/bf/src/baikal/vendor/autoload.php";
echo "PHP ", PHP_VERSION, "\n";
foreach (["twig/twig" => "3.31.1", "symfony/yaml" => "7.4.25"] as $name => $version) {
    $actual = Composer\InstalledVersions::getPrettyVersion($name);
    if ($actual !== "v".$version) {
        exit(1);
    }
    echo $name, " ", $actual, " ", Composer\InstalledVersions::getReference($name), "\n";
}
$twig = new Twig\Environment(new Twig\Loader\ArrayLoader(["test" => "{{ value }}"]));
if ($twig->render("test", Symfony\Component\Yaml\Yaml::parse("value: <ok>")) !== "&lt;ok&gt;") {
    exit(1);
}
'
paths=$(find / -xdev \( -iname 'pip' -o -iname 'pip[0-9]*' -o -iname 'pip-*.dist-info' \
    -o -iname 'setuptools*' -o -iname 'pkg_resources' -o -iname 'msgpack*' \
    -o -iname 'urllib3*' -o -iname 'certifi*' -o -iname '*.whl' \) -print)
printf '%s\n' "$paths"
if printf '%s\n' "$paths" | grep -Ev '^$|^/opt/bridge-venv/lib/python3\.14/site-packages/(urllib3|urllib3-2\.8\.0\.dist-info|certifi|certifi-2026\.11\.20\.dist-info)$'; then
    exit 1
fi
/opt/bridge-venv/bin/python -IB - <<'PY'
import certifi
import urllib3

assert certifi.__version__ == "2026.11.20"
assert urllib3.__version__ == "2.8.0"
print("certifi", certifi.__version__, certifi.where())
print("urllib3", urllib3.__version__, urllib3.__file__)
PY
/opt/bridge-venv/bin/python -IB /opt/bridge/bridge.py _vdir --version
