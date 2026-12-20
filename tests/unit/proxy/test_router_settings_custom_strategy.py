from unittest.mock import MagicMock

from litellm.proxy.proxy_server import ProxyConfig
from litellm.router_strategy.cost_latency_balanced import CostLatencyBalancedRouting


def test_custom_strategy_from_router_settings():
    router = MagicMock()
    ProxyConfig._apply_router_settings(
        router,
        {
            "routing_strategy": "simple-shuffle",
            "custom_routing_strategy": "cost-latency-balanced",
            "custom_routing_strategy_args": {"per_model_group_routing": {"small": "latency-first"}},
        },
        content_policy_owned_by_config=False,
        content_policy_rules_changed=False,
    )
    assert router.apply.call_args.args[0].settings == {"routing_strategy": "simple-shuffle"}
    strategy = router.register_plugin.call_args.args[0]
    assert isinstance(strategy, CostLatencyBalancedRouting)
    assert strategy.routing_config.per_model_group_routing["small"] == "latency-first"
