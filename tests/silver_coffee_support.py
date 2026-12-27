"""Exercise production client requests against the host's build-time catalog, without a game."""
from unittest.mock import Mock
from plans.silver_city.src.services.coffee_public import CoffeeUI
from plans.silver_city.src.services.coffee_query import catalog


def simulated_ui(runtime, target, mode="paid"):
    operations = catalog()

    def request(method, payload, **kwargs):
        args = dict(payload)
        name = args.pop("op")
        assert args.pop("mode") == mode
        op = operations[name]
        assert method == ("coffee.act" if op["write"] else "coffee.read")
        assert not op["internal"] and (not op["paid"] or mode == "paid")
        source = op["source"]
        for key, n in args.items():
            assert type(n) is int and "@" + key + "@" in source
            source = source.replace("@" + key + "@", str(n))
        assert "@" not in source
        return dict(op=name, result=runtime.execute(source))

    client = CoffeeUI(target)
    client.mode = mode
    client.host = Mock()
    client.host.request.side_effect = request
    return client
