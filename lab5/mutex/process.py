import logging
import random
import time

from constMutex import ENTER, RELEASE, ALLOW, ACTIVE, HEARTBEAT, HEARTBEAT_INTERVAL, CRASH_TIMEOUT


class Process:
    """
    Implements access management to a critical section (CS) via fully
    distributed mutual exclusion (MUTEX).

    Processes exchange messages (ENTER, ALLOW, RELEASE) timestamped with
    logical (lamport) clocks. ENTER and RELEASE messages are sent to all other
    processes, an ALLOW message only to the requesting process. All messages
    are stored in local queues sorted by logical clock time (ties are broken by
    process ID, see __cleanup_queue).

    Processes follow different behavioral patterns. An ACTIVE process competes 
    with others for accessing the critical section. A PASSIVE process will never 
    request to enter the critical section itself but will allow others to do so.

    A process sends an ENTER request to all other processes if it wants to
    enter the CS. A process that doesn't want to ENTER replies with an ALLOW
    message to the requester. A process that wants to ENTER and receives
    another ENTER request replies with an ALLOW message to the requester as
    well (which is then later in time than its own ENTER request).

    A process enters the CS if a) its ENTER message is first in the queue (it is
    the oldest pending message) AND b) all other processes have sent messages
    that are younger (either ENTER or ALLOW). RELEASE requests purge
    corresponding ENTER requests from the top of the local queues.

    Message Format:

    <Message>: (Timestamp, Process_ID, <Request_Type>)

    <Request Type>: ENTER | ALLOW  | RELEASE

    """

    def __init__(self, chan):
        self.channel = chan  # Create ref to actual channel
        self.process_id = self.channel.join('proc')  # Find out who you are
        self.all_processes: list = []  # All procs in the proc group
        self.other_processes: list = []  # Needed to multicast to others
        self.queue = []  # The request queue list
        self.clock = 0  # The current logical clock
        self.peer_name = 'unassigned'  # The original peer name
        self.peer_type = 'unassigned'  # A flag indicating behavior pattern
        self.logger = logging.getLogger("vs2lab.lab5.mutex.process.Process")
        self.last_heard: dict = {}  # Peer ID -> time of the last message received from it
        self.last_heartbeat = 0  # Time of the last own heartbeat
        # Eventually perfect failure detector (van Steen/Tanenbaum, DS4, Note 8.7)
        self.suspected: set = set()  # Peers suspected to have crashed
        self.timeout: dict = {}  # Peer ID -> current silence timeout in seconds

    def __mapid(self, id='-1'):
        # format channel member address
        if id == '-1':
            id = self.process_id
        return 'Proc-'+str(id)

    def __cleanup_queue(self):
        if len(self.queue) > 0:
            # self.queue.sort(key = lambda tup: tup[0])
            # Sort by timestamp; messages with equal timestamps are ordered by
            # process ID. IDs are strings, so they are compared
            # lexicographically (e.g. '10' < '9'). All processes compare in the
            # same way, which yields a unique order.
            self.queue.sort()
            # There should never be old ALLOW messages at the head of the queue
            while self.queue[0][2] == ALLOW:
                del (self.queue[0])
                if len(self.queue) == 0:
                    break

    def __live_queue(self):
        # View of the queue without suspected peers; their messages are kept
        # so that a withdrawn suspicion restores them (Note 8.7)
        live = [m for m in self.queue if m[1] not in self.suspected]
        # A suspected ENTER at the head can shadow old ALLOWs, see __cleanup_queue
        while live and live[0][2] == ALLOW:
            del live[0]
        return live

    def __request_to_enter(self):
        self.clock = self.clock + 1  # Increment clock value
        request_msg = (self.clock, self.process_id, ENTER)
        self.queue.append(request_msg)  # Append request to queue
        self.__cleanup_queue()  # Sort the queue
        self.channel.send_to(self.other_processes, request_msg)  # Send request

    def __allow_to_enter(self, requester):
        self.clock = self.clock + 1  # Increment clock value
        msg = (self.clock, self.process_id, ALLOW)
        self.channel.send_to([requester], msg)  # Permit other

    def __release(self):
        # need to be first in queue (ignoring suspected peers) to issue a release
        assert self.__live_queue()[0][1] == self.process_id, 'State error: inconsistent local RELEASE'

        # construct new queue from other ENTER requests (removing all ALLOWS and
        # the own ENTER, which may be behind the ENTER of a suspected peer)
        tmp = [r for r in self.queue if r[2] == ENTER and r[1] != self.process_id]
        self.queue = tmp  # and copy to new queue
        self.clock = self.clock + 1  # Increment clock value
        msg = (self.clock, self.process_id, RELEASE)
        # Multicast release notification
        self.channel.send_to(self.other_processes, msg)

    def __allowed_to_enter(self):
        # Suspected peers are ignored: neither their ENTER nor their answer counts
        queue = self.__live_queue()
        # See who has sent a message (the set will hold at most one element per sender)
        processes_with_later_message = set([req[1] for req in queue[1:]])
        # Access granted if this process is first in queue and all live others have answered (logically) later
        first_in_queue = queue[0][1] == self.process_id
        all_have_answered = set(self.other_processes) - self.suspected <= processes_with_later_message
        return first_in_queue and all_have_answered

    def __send_heartbeat(self):
        # Silence of an alive peer is bounded, so long silence suggests a crash
        if time.time() - self.last_heartbeat >= HEARTBEAT_INTERVAL:
            self.last_heartbeat = time.time()
            self.channel.send_to(self.other_processes, (self.clock, self.process_id, HEARTBEAT))

    def __detect_crashes(self):
        now = time.time()
        for peer in self.other_processes:
            if peer not in self.suspected and now - self.last_heard[peer] > self.timeout[peer]:
                self.suspected.add(peer)
                self.logger.warning("{} suspects crash of {}: silent for {:.1f} s.".format(
                    self.__mapid(), self.__mapid(peer), now - self.last_heard[peer]))

    def __heard_from(self, peer):
        self.last_heard[peer] = time.time()  # Every message is a sign of life
        if peer in self.suspected:
            # False suspicion: stop suspecting and be more patient with this peer
            self.suspected.remove(peer)
            self.timeout[peer] *= 2
            self.logger.warning("{} no longer suspects {}, timeout raised to {} s.".format(
                self.__mapid(), self.__mapid(peer), self.timeout[peer]))

    def __receive(self):
        self.__send_heartbeat()
        # Pick up any message
        _receive = self.channel.receive_from(self.other_processes, 3)
        if _receive:
            msg = _receive[1]
            self.__heard_from(msg[1])

            self.clock = max(self.clock, msg[0])  # Adjust clock value...
            self.clock = self.clock + 1  # ...and increment

            self.logger.debug("{} received {} from {}.".format(
                self.__mapid(), msg[2], self.__mapid(msg[1])))

            if msg[2] == HEARTBEAT:
                pass  # Only liveness information, not queued
            elif msg[2] == ENTER:
                self.queue.append(msg)  # Append an ENTER request
                # and unconditionally allow (don't want to access CS oneself)
                self.__allow_to_enter(msg[1])
            elif msg[2] == ALLOW:
                self.queue.append(msg)  # Append an ALLOW
            elif msg[2] == RELEASE:
                # The requester's ENTER need not be first: it may have ignored a
                # crashed peer whose ENTER is still ahead in this queue
                enter = [m for m in self.queue if m[1] == msg[1] and m[2] == ENTER]
                assert enter, 'State error: inconsistent remote RELEASE'
                self.queue.remove(enter[0])

            self.__cleanup_queue()  # Finally sort and cleanup the queue
        else:
            self.logger.info("{} timed out on RECEIVE. Local queue: {}".
                             format(self.__mapid(),
                                    list(map(lambda msg: (
                                        'Clock '+str(msg[0]),
                                        self.__mapid(msg[1]),
                                        msg[2]), self.queue))))
        self.__detect_crashes()

    def init(self, peer_name, peer_type):
        self.channel.bind(self.process_id)

        self.all_processes = list(self.channel.subgroup('proc'))
        # sort string elements by numerical order
        self.all_processes.sort(key=lambda x: int(x))

        self.other_processes = list(self.channel.subgroup('proc'))
        self.other_processes.remove(self.process_id)

        self.peer_name = peer_name  # assign peer name
        self.peer_type = peer_type  # assign peer behavior
        # Start the silence timers now, all peers are alive after bootstrapping
        self.last_heard = {peer: time.time() for peer in self.other_processes}
        self.timeout = {peer: CRASH_TIMEOUT for peer in self.other_processes}

        self.logger.info("{} joined channel as {}.".format(
            peer_name, self.__mapid()))

    def run(self):
        while True:
            # Enter the critical section if
            # 1) there is more than one process in the group and
            # 2) this peer has active behavior and
            # 3) random is true
            if len(self.all_processes) > 1 and \
                    self.peer_type == ACTIVE and \
                    random.choice([True, False]):
                self.logger.debug("{} wants to ENTER CS at CLOCK {}."
                                  .format(self.__mapid(), self.clock))

                self.__request_to_enter()
                while not self.__allowed_to_enter():
                    self.__receive()

                # Stay in CS for some time ...
                sleep_time = random.randint(0, 2000)
                self.logger.debug("{} enters CS for {} milliseconds."
                                  .format(self.__mapid(), sleep_time))
                if self.suspected:
                    self.logger.info("{} enters CS ignoring suspected {}.".format(
                        self.__mapid(), [self.__mapid(p) for p in self.suspected]))
                print(" CS <- {}".format(self.__mapid()))
                time.sleep(sleep_time/1000)

                # ... then leave CS
                print(" CS -> {}".format(self.__mapid()))
                self.__release()
                continue

            # Occasionally receive and serve messages of other processes
            if random.choice([True, False]):
                self.__receive()
