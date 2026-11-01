import time
import traceback

import click
from flask import current_app

from app import redis_cache
from app.api.v1.formats_namespace import cached_format_helper, cached_top_pokemon_helper
from app.api.v1.utils import get_lookback_timestamp_from_key
from app.api.v1.matches_namespace import cached_best_matches_helper
from app.api.v1.pokemon_namespace import cached_pokemon_usage_helper, cached_pokemon_detail_helper
from app.tasks import bp


@bp.cli.group()
def cacheops():
    pass

def delete_keys(match_pattern):
    cursor = 0
    while True:
        cursor, keys = redis_cache.scan(cursor=cursor, match=match_pattern, count=100)
        if len(keys) > 0:
            redis_cache.delete(*keys)
            click.echo(f"deleted keys {keys}")
        if cursor == 0:
            return

def get_matching_keys(match_pattern):
    cursor = 0
    key_list = []
    while True:
        cursor, keys = redis_cache.scan(cursor=cursor, match=match_pattern, count=100)
        key_list.extend(keys)
        if cursor == 0:
            return key_list

@cacheops.command('clear-all')
def clear():
    redis_cache.flushall()

@cacheops.command('clear-pokemon')
def clear_pokemon():
    delete_keys("pokemon_stats:v*")

@cacheops.command('clear-format')
@click.option('--format_id', '-f', type=int)
def clear_format(format_id):
    delete_keys(f"format_stats:v1:{format_id}:*")
    delete_keys(f"format_pokemon_stats:v1:{format_id}:*")
    delete_keys(f"pokemon_usage_change:v1:{format_id}:*")
    delete_keys(f"best_matches_prev_day:{format_id}")

def clear_best_matches():
    delete_keys(f"best_matches_prev_day:*")

@cacheops.command('echo-keys')
def echo_keys():
    cursor = 0
    while True:
        cursor, keys = redis_cache.scan(cursor=cursor, match="*", count=100)
        for key in keys:
            print(key)
        if cursor == 0:
            return

def execute_and_time(cache_name, method, *args, **kwargs):
    click.echo(f"-----------------------------------------------\nPopulating {cache_name} cache...")
    start_time = time.perf_counter()
    try:
        with current_app.test_request_context(base_url=current_app.config["BASE_URL"]):
            result = method(*args, **kwargs)
        elapsed = time.perf_counter() - start_time
        click.echo(f"Finished populating {cache_name} cache (took {elapsed:.2f} seconds)")
        return result
    except Exception as e:
        elapsed = time.perf_counter() - start_time
        click.echo(
            f"Error populating {cache_name} cache after {elapsed:.2f} seconds: "
            f"{type(e).__module__}.{type(e).__name__}: {e!r}\n{traceback.format_exc()}",
            err=True,
        )
        return None

@cacheops.command('warm')
@click.pass_context
@click.option('--format_id', '-f', type=int)
@click.option('--api_version', '-v', type=int, default=1, help="Version of the API to warm the cache for.")
def warm(ctx, format_id, api_version):
    click.echo(f"Warming cache for format_id={format_id} and api_version={api_version}")
    if api_version == 0:
        click.echo("WARNING: api v0 is deprecated. No cache is maintained for these endpoints any longer.")
        delete_keys("*:v0:*")
        return

    if format_id is None:
        format_id = current_app.config.get('CURRENT_FORMAT_ID')
    
    #delete old format keys
    click.echo("Deleting all format-related cache keys")
    ctx.invoke(clear_format, format_id=format_id)

    # warm cache for endpoint 'best_previous_day'
    execute_and_time("best matches", cached_best_matches_helper, format_id)

    for lookback_cache_key in ('all', '30days', 'week', 'day'):
        click.echo(f"-----------------------------------------------\n"
                   f"Processing lookback cache key '{lookback_cache_key}'")
        lookback_timestamp = get_lookback_timestamp_from_key(lookback_cache_key)
        execute_and_time(f"format (lookback={lookback_cache_key})",
                         cached_format_helper,
                         format_id, lookback_cache_key, lookback_timestamp)
        if lookback_cache_key != 'all':
            # this calculates the change in pokemon usage over a given time period, so 'all' is not applicable here
            execute_and_time(f"pokemon usage (lookback={lookback_cache_key})",
                             cached_pokemon_usage_helper,
                             format_id, lookback_cache_key)

        # if either this is the default format, or the default lookback period ('all'), then cache responses for the top
        # N pokemon's details as well.
        if format_id == current_app.config.get('CURRENT_FORMAT_ID') or lookback_cache_key == 'all':
            top_pokemon_list = execute_and_time(f"format top pokemon (lookback={lookback_cache_key})",
                                                cached_top_pokemon_helper,
                                                format_id, lookback_cache_key, lookback_timestamp)
            top_pokemon_count = 50 \
                if format_id == current_app.config.get('CURRENT_FORMAT_ID') and lookback_cache_key == 'all' \
                else 10
            top_pokemon_ids = [x[0] for x in top_pokemon_list[:top_pokemon_count]]

            # cache_key = f"pokemon_stats:v1:{format_id}:{pokemon_id}:{lookback_cache_key}"
            pokemon_cache_keys = get_matching_keys(f"pokemon_stats:v{api_version}:{format_id}:*:{lookback_cache_key}")
            cached_pokemon_ids = [int(x.split(':')[-2]) for x in pokemon_cache_keys]

            # loop through new top pokemon, delete existing cache entries if present, then update cache with new data
            for pokemon_id in top_pokemon_ids:
                if pokemon_id in cached_pokemon_ids:
                    delete_keys(f"pokemon_stats:v{api_version}:{format_id}:{pokemon_id}:{lookback_cache_key}")
                    cached_pokemon_ids.remove(pokemon_id)
                execute_and_time(f"pokemon detail (id={pokemon_id}, lookback={lookback_cache_key})",
                                 cached_pokemon_detail_helper,
                                 format_id, pokemon_id, lookback_cache_key)

            # delete any old pokemon cache keys that weren't removed as part of the above
            if len(cached_pokemon_ids) > 0:
                click.echo(f"Will remove outdated cache keys for pokemon with ids {cached_pokemon_ids}")
                for pokemon_id in cached_pokemon_ids:
                    delete_keys(f"pokemon_stats:v{api_version}:{format_id}:{pokemon_id}:{lookback_cache_key}")

        # otherwise just delete any pokemon detail cache entries that were created through user requests
        else:
            click.echo(f"-----------------------------------------------\nDeleting pokemon stat cache entries for "
                       f"format_id={format_id} and lookback={lookback_cache_key}")
            delete_keys(f"pokemon_stats:v{api_version}:{format_id}:*:{lookback_cache_key}")
