#!/usr/bin/env bash
# Runs inside the disposable OpenSearch image, also as a GitLab service.
set -euo pipefail

cd /usr/share/opensearch
state_dir="${OPENSEARCH_TEST_STATE_DIR:-$CI_PROJECT_DIR/.ci-opensearch/$CI_JOB_ID}"
mkdir -p "$state_dir"

if [[ -f config/search-test.p12 ]]; then
    export DISABLE_INSTALL_DEMO_CONFIG=true
    exec ./opensearch-docker-entrypoint.sh opensearch
fi

# Keep the bundled authentication and transport security. Replace only the demo
# HTTP certificate so clients can verify the actual local/CI DNS names and IP.
plugins/opensearch-security/tools/install_demo_configuration.sh -y -i -s
jdk/bin/keytool -genkeypair -alias search-test -keyalg RSA -keysize 2048 \
    -dname CN=opensearch -ext SAN=dns:opensearch,dns:localhost,dns:docker,ip:127.0.0.1 \
    -ext bc:critical=ca:true -ext ku:critical=digitalSignature,keyEncipherment,keyCertSign \
    -validity 2 -storetype PKCS12 -keystore config/search-test.p12 \
    -storepass search-test-only -keypass search-test-only -noprompt
jdk/bin/keytool -exportcert -rfc -alias search-test \
    -keystore config/search-test.p12 -storepass search-test-only \
    -file "$state_dir/ca.pem"
sed -i '/^plugins.security.ssl.http.pem/d' config/opensearch.yml
cat >> config/opensearch.yml <<'CONFIG'
plugins.security.ssl.http.keystore_type: PKCS12
plugins.security.ssl.http.keystore_filepath: search-test.p12
plugins.security.ssl.http.keystore_password: search-test-only
discovery.type: single-node
CONFIG

export DISABLE_INSTALL_DEMO_CONFIG=true
exec ./opensearch-docker-entrypoint.sh opensearch
