external_url 'https://gitlab.internal:8443'
nginx['listen_port'] = 8443
nginx['ssl_certificate'] = "/etc/gitlab/ssl/gitlab.internal.crt"
nginx['ssl_certificate_key'] = "/etc/gitlab/ssl/gitlab.internal.key"
letsencrypt['enable'] = false
puma['worker_processes'] = 0
sidekiq['concurrency'] = 5
prometheus_monitoring['enable'] = false
gitlab_rails['usage_ping_enabled'] = false
gitlab_rails['gitlab_default_projects_features_container_registry'] = false
gitlab_rails['env'] = { 'MALLOC_CONF' => 'dirty_decay_ms:1000,muzzy_decay_ms:1000' }
