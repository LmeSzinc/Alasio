"""
Tests for the base ObjectStore contract: the default verify_many().

The default batch proof serves only what the listing already states: an
entry carrying its content MD5 yields that digest, an entry without a digest
raises IncompleteStore, and the results follow the input order.
"""

import hashlib

import pytest

from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
from alasio.deploy_dev.store import ObjectInfo, ObjectStore, VerifyProgress, VerifyRequest, VerifyResult

pytestmark = [
    pytest.mark.parallel,
]


def make_request(relative, data=b'data', md5=None):
    """
    Build one verify request for a key.

    Args:
        relative (str): Relative key of the object
        data (bytes): Content whose size is reported. Defaults to b'data'
        md5 (str): MD5 the listing reports, the MD5 of data when None

    Returns:
        VerifyRequest: The request with a listing info of the content
    """
    return VerifyRequest(
        relative=relative,
        info=ObjectInfo(
            size=len(data),
            last_modified=0.0,
            md5=hashlib.md5(data).hexdigest() if md5 is None else md5,
        ),
    )


async def collect(store, requests):
    """
    Consume verify_many() of a store into a list.

    Args:
        store (ObjectStore): The store
        requests (list[VerifyRequest]): The requests

    Returns:
        list[VerifyResult]: The results, in yield order
    """
    results = []
    results_generator = store.verify_many(requests)
    try:
        async for result in results_generator:
            results.append(result)
    finally:
        await results_generator.aclose()
    return results


class TestVerifyManyDefault:
    """The default verify_many() of the base ObjectStore."""

    @pytest.mark.trio
    async def test_listing_md5_is_yielded_in_input_order(self):
        """Every request whose listing carries an MD5 yields that MD5 once."""
        store = ObjectStore()
        requests = [make_request('a'), make_request('b'), make_request('c')]
        results = await collect(store, requests)
        assert [type(result) for result in results] == [VerifyResult] * 3
        assert results == [
            VerifyResult(relative=request.relative, md5=request.info.md5)
            for request in requests
        ]
        assert [result.via for result in results] == ['', '', '']

    @pytest.mark.trio
    async def test_empty_batch_yields_nothing(self):
        """An empty batch yields no result and raises nothing."""
        store = ObjectStore()
        assert await collect(store, []) == []

    @pytest.mark.trio
    async def test_an_entry_without_a_digest_is_incomplete(self):
        """The base store cannot prove an object the listing gives no digest of."""
        store = ObjectStore()
        requests = [make_request('missing', md5='')]
        with pytest.raises(IncompleteStore, match='missing') as caught:
            await collect(store, requests)
        assert 'no MD5 of its content' in str(caught.value)

    @pytest.mark.trio
    async def test_on_progress_reports_each_proof_before_its_result(self):
        """Every proven entry is reported through on_progress right before yield."""
        store = ObjectStore()
        requests = [make_request('a'), make_request('b')]
        order = []

        def on_progress(event):
            order.append(('progress', event))

        results_generator = store.verify_many(requests, on_progress=on_progress)
        try:
            async for result in results_generator:
                order.append(('result', result.relative))
        finally:
            await results_generator.aclose()
        assert order == [
            ('progress', VerifyProgress(relative='a')),
            ('result', 'a'),
            ('progress', VerifyProgress(relative='b')),
            ('result', 'b'),
        ]

    @pytest.mark.trio
    async def test_results_before_the_incomplete_entry_were_yielded(self):
        """A failing entry stops the batch after the entries already proven."""
        store = ObjectStore()
        requests = [make_request('ok'), make_request('missing', md5='')]
        results = []
        results_generator = store.verify_many(requests)
        try:
            with pytest.raises(IncompleteStore, match='missing'):
                async for result in results_generator:
                    results.append(result)
        finally:
            await results_generator.aclose()
        assert results == [
            VerifyResult(relative='ok', md5=requests[0].info.md5)
        ]
        assert results[0].via == ''
