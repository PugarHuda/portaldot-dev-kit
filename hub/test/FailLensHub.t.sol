// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {FailLensHub} from "../src/FailLensHub.sol";

// ponytail: minimal cheatcode interface instead of vendoring forge-std.
interface Vm {
    function prank(address) external;
    function deal(address, uint256) external;
    function warp(uint256) external;
    function expectRevert(bytes4) external;
}

contract Rejecter {} // no receive(): any transfer to it fails

contract FailLensHubTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    FailLensHub hub;
    address poster = address(0xA11CE);
    address helper = address(0xB0B);
    address voter = address(0xCA7);

    function setUp() public {
        hub = new FailLensHub();
        vm.deal(poster, 100 ether);
        vm.deal(voter, 10 ether);
    }

    function _post() internal returns (uint256 id) {
        vm.prank(poster);
        id = hub.postBounty{value: 5 ether}(bytes32(uint256(1)), "deploy fails with 80.39");
    }

    function test_award_pays_helper_and_closes() public {
        uint256 id = _post();
        vm.prank(helper);
        hub.answer(id, "call revive.map_account first");
        vm.prank(poster);
        hub.award(id, 0);
        require(helper.balance == 5 ether, "helper paid");
        require(address(hub).balance == 0, "hub empty");
        vm.prank(poster);
        vm.expectRevert(FailLensHub.Closed.selector);
        hub.award(id, 0);
    }

    function test_only_poster_awards() public {
        uint256 id = _post();
        vm.prank(helper);
        hub.answer(id, "x");
        vm.prank(helper);
        vm.expectRevert(FailLensHub.NotPoster.selector);
        hub.award(id, 0);
    }

    function test_poster_cannot_answer_own() public {
        uint256 id = _post();
        vm.prank(poster);
        vm.expectRevert(FailLensHub.SelfAction.selector);
        hub.answer(id, "x");
    }

    function test_refund_only_after_window() public {
        uint256 id = _post();
        vm.prank(poster);
        vm.expectRevert(FailLensHub.TooEarly.selector);
        hub.refund(id);
        vm.warp(block.timestamp + 14 days);
        uint256 before = poster.balance;
        vm.prank(poster);
        hub.refund(id);
        require(poster.balance == before + 5 ether, "refunded");
    }

    function test_award_to_rejecting_helper_reverts_atomically() public {
        uint256 id = _post();
        address bad = address(new Rejecter());
        vm.prank(bad);
        hub.answer(id, "x");
        vm.prank(poster);
        vm.expectRevert(FailLensHub.TransferFailed.selector);
        hub.award(id, 0);
        (,,, bool closed,,) = hub.bounties(id);
        require(!closed && address(hub).balance == 5 ether, "state rolled back");
    }

    function test_fix_upvote_once_and_tip() public {
        vm.prank(helper);
        uint256 id = hub.submitFix("revive.AccountUnmapped", "ipfs://fix");
        vm.prank(helper);
        vm.expectRevert(FailLensHub.SelfAction.selector);
        hub.upvote(id);
        vm.prank(voter);
        hub.upvote(id);
        vm.prank(voter);
        vm.expectRevert(FailLensHub.AlreadyUpvoted.selector);
        hub.upvote(id);
        vm.prank(voter);
        hub.tip{value: 1 ether}(id);
        (, uint32 up, uint256 tipped,,) = hub.fixes(id);
        require(up == 1 && tipped == 1 ether && helper.balance == 1 ether, "fix state");
    }

    function test_zero_value_rejected() public {
        vm.prank(poster);
        vm.expectRevert(FailLensHub.Empty.selector);
        hub.postBounty(bytes32(0), "");
    }
}
