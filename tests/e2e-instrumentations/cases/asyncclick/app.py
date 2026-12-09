"""Exercise the asyncclick instrumentation and exit."""

from asyncclick import command, echo, option


@command()
@option("--item-id", type=int, required=True)
async def checkout(item_id: int) -> None:
    echo(f"checked out item {item_id}")


checkout(args=["--item-id", "7"], prog_name="checkout", standalone_mode=False)
