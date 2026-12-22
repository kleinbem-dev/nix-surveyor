# Applied to one evaluated NixOS configuration, after its settings: the module
# files it loaded and every option under `namespaces` (attribute paths,
# `[ [ "my" ] ]`), for the system and for each home-manager user.
# `submoduleValues = false` leaves booleans inside submodules unread, for a
# host where one of them doesn't evaluate.
{ namespaces, submoduleValues }:
c:
let
  inherit (builtins)
    attrValues
    concatLists
    concatMap
    isAttrs
    mapAttrs
    ;

  # A disabled module's imports aren't loaded through it.
  flat =
    n: [ { inherit (n) file disabled; } ] ++ (if n.disabled then [ ] else concatMap flat n.imports);

  isOpt = v: (v._type or "") == "option";
  children =
    tree:
    removeAttrs tree [
      "_module"
      "_freeformOptions"
    ];
  each = f: tree: concatLists (attrValues (mapAttrs f (children tree)));

  # A submodule whose evaluated options can be walked like the top level.
  isSub = v: (v.type.name or "") == "submodule" && v ? valueMeta.configuration.options;

  entry = loc: v: {
    inherit loc;
    type = v.type.name or "";
    declarations = v.declarations or [ ];
    positions = map (p: { inherit (p) file line; }) (v.declarationPositions or [ ]);
  };

  # Only booleans: they say where a feature is on, and are cheap to force.
  value =
    v:
    if (v.type.name or "") != "bool" then
      null
    else
      let
        r = builtins.tryEval v.value;
      in
      if r.success then r.value else null;

  dropFirst =
    pred: l:
    (builtins.foldl'
      (a: e: if !a.done && pred e then a // { done = true; } else a // { out = a.out ++ [ e ]; })
      {
        done = false;
        out = [ ];
      }
      l
    ).out;

  # While nothing overrides it, the module system lists the default as a
  # definition from the declaring file.
  defaultOnly = v: (v.highestPrio or 0) == 1500 && v ? default && v.declarations or [ ] != [ ];
  setters =
    v: if defaultOnly v then dropFirst (f: f == builtins.head v.declarations) v.files else v.files;
  definitions =
    v:
    if defaultOnly v then
      dropFirst (d: d.file == builtins.head v.declarations) v.definitionsWithLocations
    else
      v.definitionsWithLocations;

  # Element options of `attrsOf`/`listOf` submodules (`<name>`, `*`) and of
  # wrapped ones (`nullOr`). No element is evaluated, so who sets them is
  # unknown: `files = null`.
  declared = loc: type: declaredIn (type.getSubOptions loc);
  declaredIn = each (
    _: o:
    if isOpt o then
      [
        (
          entry o.loc o
          // {
            files = null;
            value = null;
          }
        )
      ]
      ++ declared o.loc o.type
    else if isAttrs o then
      declaredIn o
    else
      [ ]
  );

  # mkIf, mkOverride, mkOrder and mkMerge around an attrset definition. A
  # mkIf's condition is not evaluated here: a switched-off definition inside a
  # submodule still counts.
  expand =
    d:
    let
      v = d.value;
      t = v._type or "";
    in
    if !(isAttrs v) then
      [ ]
    else if t == "if" || t == "override" || t == "order" then
      expand {
        inherit (d) file;
        value = v.content;
      }
    else if t == "merge" then
      concatMap (
        x:
        expand {
          inherit (d) file;
          value = x;
        }
      ) v.contents
    else
      [ d ];

  # The config part of a submodule's definitions. Functions and `imports`
  # inside a submodule are not followed.
  inner =
    v: defs:
    let
      shorthand = v.type.functor.payload.shorthandOnlyDefinesConfig or false;
    in
    concatMap (
      d:
      if !shorthand && (d.value ? config || d.value ? options) then
        expand {
          inherit (d) file;
          value = d.value.config or { };
        }
      else
        [ d ]
    ) (concatMap expand defs);

  # Inside a submodule, who sets each option is read from the attribute names
  # of the raw definitions. `.files` would force every definition's value, and
  # a switched-off entry may hold one that doesn't evaluate
  # (`config.sops.secrets.<missing>.path`), which tryEval can't catch.
  raw =
    loc: defs:
    each (
      n: o:
      let
        l = loc ++ [ n ];
        here = concatMap (
          d:
          if d.value ? ${n} then
            [
              {
                inherit (d) file;
                value = d.value.${n};
              }
            ]
          else
            [ ]
        ) defs;
      in
      if isOpt o then
        [
          (
            entry l o
            // {
              files = map (d: d.file) here;
              value = if submoduleValues then value o else null;
            }
          )
        ]
        ++ (if isSub o then raw l (inner o here) o.valueMeta.configuration.options else declared l o.type)
      else if isAttrs o then
        raw l (concatMap expand here) o
      else
        [ ]
    );

  walk =
    loc: v:
    if isOpt v then
      [
        (
          entry loc v
          // {
            files = setters v;
            value = value v;
          }
        )
      ]
      ++ (
        if isSub v then
          raw loc (inner v (definitions v)) v.valueMeta.configuration.options
        else
          declared loc v.type
      )
    else if isAttrs v then
      each (n: walk (loc ++ [ n ])) v
    else
      [ ];

  # The options under a namespace. One that points inside a submodule option
  # is walked from that option, which is where its definitions are.
  under =
    ns: tree:
    let
      n = builtins.length ns;
      go =
        loc: rest: v:
        if rest == [ ] || isOpt v then
          walk loc v
        else if isAttrs v && v ? ${builtins.head rest} then
          go (loc ++ [ (builtins.head rest) ]) (builtins.tail rest) v.${builtins.head rest}
        else
          [ ];
    in
    builtins.filter (
      o: builtins.length o.loc >= n && builtins.genList (builtins.elemAt o.loc) n == ns
    ) (go [ ] ns tree);

  survey = cfg: {
    files = concatMap flat cfg.graph;
    options = concatMap (ns: under ns cfg.options) namespaces;
  };
in
{
  nixos = survey c;
  hm = mapAttrs (_: u: survey u.configuration) (c.options.home-manager.users.valueMeta.attrs or { });
}
