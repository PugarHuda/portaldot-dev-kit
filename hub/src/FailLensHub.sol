// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

/// FailLens Hub: the community side of pdk's FailLens.
///  - Help Board: post a failed tx with a POT bounty; helpers answer; the poster awards one.
///  - Fix KB: anyone submits a fix for an error key (e.g. "revive.AccountUnmapped");
///    others upvote it once and can tip its author directly.
/// Long text lives off-chain (IPFS / gist); the contract stores a short string pointer.
contract FailLensHub {
    uint256 public constant REFUND_AFTER = 14 days;

    struct Bounty {
        address poster;
        uint256 amount;
        uint64 createdAt;
        bool closed;
        bytes32 txHash; // the failed extrinsic / tx
        string note;
    }

    struct Answer {
        address helper;
        string body;
    }

    struct Fix {
        address author;
        uint32 upvotes;
        uint256 tipped;
        string errorKey;
        string body;
    }

    Bounty[] public bounties;
    mapping(uint256 => Answer[]) public answers;
    Fix[] public fixes;
    mapping(uint256 => mapping(address => bool)) public upvoted;

    event BountyPosted(uint256 indexed id, address indexed poster, bytes32 txHash, uint256 amount);
    event Answered(uint256 indexed id, uint256 indexed answerIdx, address indexed helper);
    event Awarded(uint256 indexed id, uint256 answerIdx, address indexed helper, uint256 amount);
    event Refunded(uint256 indexed id);
    event FixSubmitted(uint256 indexed id, address indexed author, string errorKey);
    event Upvoted(uint256 indexed id, address indexed voter);
    event Tipped(uint256 indexed id, address indexed from, uint256 amount);

    error Empty();
    error NotPoster();
    error Closed();
    error BadIndex();
    error TooEarly();
    error SelfAction();
    error AlreadyUpvoted();
    error TransferFailed();

    // ---- Help Board ----

    function postBounty(bytes32 txHash, string calldata note) external payable returns (uint256 id) {
        if (msg.value == 0) revert Empty();
        id = bounties.length;
        bounties.push(Bounty(msg.sender, msg.value, uint64(block.timestamp), false, txHash, note));
        emit BountyPosted(id, msg.sender, txHash, msg.value);
    }

    function answer(uint256 id, string calldata body) external returns (uint256 idx) {
        Bounty storage b = _open(id);
        if (msg.sender == b.poster) revert SelfAction();
        if (bytes(body).length == 0) revert Empty();
        idx = answers[id].length;
        answers[id].push(Answer(msg.sender, body));
        emit Answered(id, idx, msg.sender);
    }

    function award(uint256 id, uint256 idx) external {
        Bounty storage b = _open(id);
        if (msg.sender != b.poster) revert NotPoster();
        if (idx >= answers[id].length) revert BadIndex();
        b.closed = true; // effects before the transfer: no reentrancy window
        address helper = answers[id][idx].helper;
        _send(helper, b.amount);
        emit Awarded(id, idx, helper, b.amount);
    }

    /// Poster takes the bounty back if nobody was awarded after REFUND_AFTER.
    function refund(uint256 id) external {
        Bounty storage b = _open(id);
        if (msg.sender != b.poster) revert NotPoster();
        if (block.timestamp < b.createdAt + REFUND_AFTER) revert TooEarly();
        b.closed = true;
        _send(b.poster, b.amount);
        emit Refunded(id);
    }

    // ---- Fix KB ----

    function submitFix(string calldata errorKey, string calldata body) external returns (uint256 id) {
        if (bytes(errorKey).length == 0 || bytes(body).length == 0) revert Empty();
        id = fixes.length;
        fixes.push(Fix(msg.sender, 0, 0, errorKey, body));
        emit FixSubmitted(id, msg.sender, errorKey);
    }

    function upvote(uint256 id) external {
        Fix storage f = _fix(id);
        if (msg.sender == f.author) revert SelfAction();
        if (upvoted[id][msg.sender]) revert AlreadyUpvoted();
        upvoted[id][msg.sender] = true;
        f.upvotes++;
        emit Upvoted(id, msg.sender);
    }

    /// Tips go straight to the fix author; the contract never holds them.
    function tip(uint256 id) external payable {
        Fix storage f = _fix(id);
        if (msg.value == 0) revert Empty();
        f.tipped += msg.value;
        _send(f.author, msg.value);
        emit Tipped(id, msg.sender, msg.value);
    }

    // ---- views ----

    function bountyCount() external view returns (uint256) { return bounties.length; }
    function fixCount() external view returns (uint256) { return fixes.length; }
    function answerCount(uint256 id) external view returns (uint256) { return answers[id].length; }

    // ---- internal ----

    function _open(uint256 id) private view returns (Bounty storage b) {
        if (id >= bounties.length) revert BadIndex();
        b = bounties[id];
        if (b.closed) revert Closed();
    }

    function _fix(uint256 id) private view returns (Fix storage) {
        if (id >= fixes.length) revert BadIndex();
        return fixes[id];
    }

    function _send(address to, uint256 amount) private {
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
    }
}
